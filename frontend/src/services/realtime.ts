/**
 * AQS Real-Time Event Stream Service
 * Connects to FastAPI SSE endpoint /api/v1/realtime/stream using Fetch API with ReadableStream.
 *
 * SECURITY GUARANTEE:
 * Transmits authentication credentials strictly via HTTP 'Authorization: Bearer <token>' header.
 * NEVER puts tokens in URL query strings, preventing exposure in browser history, URL logs, or proxies.
 */

import { API_BASE_URL, getActiveBearerToken } from './api';

export const REALTIME_STREAM_URL = `${API_BASE_URL}/realtime/stream`;

export interface RealtimeEventPayload {
  type: string;
  id?: string;
  data?: any;
  timestamp: string;
}

export type RealtimeEventHandler = (event: RealtimeEventPayload) => void;

class RealtimeStreamManager {
  private abortController: AbortController | null = null;
  private listeners: Set<RealtimeEventHandler> = new Set();
  private reconnectTimeout: number | null = null;
  private pollInterval: number | null = null;
  private reconnectDelayMs: number = 5000;
  private isConnected: boolean = false;
  private isDisconnected: boolean = false;

  public async connect(token?: string) {
    if (typeof window === 'undefined' || !window.fetch) return;
    if (this.abortController || this.pollInterval !== null) return;
    this.isDisconnected = false;

    this.abortController = new AbortController();
    const authToken = token || (await getActiveBearerToken());
    if (!authToken) {
      this.abortController = null;
      return;
    }

    try {
      // Connect to SSE stream strictly via HTTP Authorization Header (NO tokens in URLs)
      const response = await fetch(REALTIME_STREAM_URL, {
        method: 'GET',
        headers: {
          'Authorization': `Bearer ${authToken}`,
          'Accept': 'text/event-stream',
        },
        signal: this.abortController.signal,
      });

      if (response.status === 401 || response.status === 403) {
        this.disconnect();
        return;
      }

      if (!response.ok) {
        this.handleDisconnect(token);
        return;
      }

      const contentType = response.headers.get('content-type') || '';
      if (contentType.includes('application/json')) {
        // Serverless production mode: backend signals bounded polling instead of infinite SSE
        let pollMs = 30000;
        try {
          const info = await response.json();
          if (typeof info?.poll_interval_ms === 'number' && info.poll_interval_ms >= 15000) {
            pollMs = info.poll_interval_ms;
          }
        } catch {
          // Keep default 30s polling interval
        }
        this.abortController = null;
        this.isConnected = true;
        this.reconnectDelayMs = 5000;
        this.startPolling(pollMs);
        return;
      }

      if (!response.body) {
        this.handleDisconnect(token);
        return;
      }

      this.isConnected = true;
      this.reconnectDelayMs = 5000;
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split('\n\n');
        buffer = blocks.pop() || '';

        for (const block of blocks) {
          for (const line of block.split('\n')) {
            if (line.startsWith('data: ')) {
              try {
                const payload: RealtimeEventPayload = JSON.parse(line.slice(6));
                this.notifyListeners(payload);
              } catch {
                // Heartbeat ping or unformatted text
              }
            }
          }
        }
      }
      if (!this.isDisconnected) {
        this.handleDisconnect(token);
      }
    } catch (err: any) {
      if (err.name !== 'AbortError' && !this.isDisconnected) {
        this.handleDisconnect(token);
      }
    }
  }

  private startPolling(intervalMs: number) {
    if (this.pollInterval !== null || typeof window === 'undefined') return;
    this.pollInterval = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) {
        return;
      }
      this.notifyListeners({
        type: 'POLL_REFRESH',
        timestamp: new Date().toISOString(),
      });
    }, intervalMs);
  }

  private handleDisconnect(token?: string) {
    this.isConnected = false;
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }
    if (this.isDisconnected) return;
    const delay = this.reconnectDelayMs;
    this.reconnectDelayMs = Math.min(30000, this.reconnectDelayMs * 2);
    if (!this.reconnectTimeout) {
      this.reconnectTimeout = window.setTimeout(() => {
        this.reconnectTimeout = null;
        if (!this.isDisconnected) {
          this.connect(token);
        }
      }, delay);
    }
  }

  public disconnect() {
    this.isDisconnected = true;
    if (this.reconnectTimeout !== null) {
      window.clearTimeout(this.reconnectTimeout);
      this.reconnectTimeout = null;
    }
    if (this.pollInterval !== null) {
      window.clearInterval(this.pollInterval);
      this.pollInterval = null;
    }
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }
    this.isConnected = false;
  }

  public subscribe(handler: RealtimeEventHandler): () => void {
    this.listeners.add(handler);
    return () => {
      this.listeners.delete(handler);
    };
  }

  private notifyListeners(event: RealtimeEventPayload) {
    this.listeners.forEach((handler) => {
      try {
        handler(event);
      } catch (err) {
        console.error('[AQS Realtime] Listener error:', err);
      }
    });
  }

  public get connected() {
    return this.isConnected;
  }
}

export const realtimeStream = new RealtimeStreamManager();
