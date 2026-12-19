/**
 * AQS Backend API Client
 * Connects frontend components and WorkflowContext to FastAPI endpoints.
 * Includes graceful fallback to local data when backend is not running.
 */

export function resolveApiBaseUrl(envUrl?: string): string {
  const configured = (envUrl ?? import.meta.env?.VITE_API_BASE_URL ?? '').trim();
  if (!configured) {
    return typeof window !== 'undefined' ? '/api/v1' : 'http://127.0.0.1:8001/api/v1';
  }
  const clean = configured.replace(/\/+$/, '');
  return clean.endsWith('/api/v1') ? clean : `${clean}/api/v1`;
}

export const API_BASE_URL = resolveApiBaseUrl();

export function resolveRealtimeStreamUrl(base = API_BASE_URL): string {
  return `${base}/realtime/stream`;
}

export interface ApiFetchOptions extends RequestInit {
  role?: string;
  bypassCache?: boolean;
  _isRetry?: boolean;
  timeoutMs?: number;
}

export interface TimetableGenerationResponse {
  status: string;
  timetable_id: string;
  slots_generated: number;
  slots: Array<Record<string, unknown>>;
  is_complete: boolean;
  required_session_count: number;
  scheduled_session_count: number;
  unscheduled_session_count: number;
  required_hours: number;
  scheduled_hours: number;
  unscheduled_sessions: Array<{
    subject_id?: string;
    subject_name?: string;
    section?: string;
    required_duration?: number;
    batch?: string | null;
    event_id?: string | null;
    reason: string;
  }>;
  unscheduled_reasons: string[];
  solver_status?: string | null;
  generation_diagnostics: Record<string, unknown>;
  diagnostics?: { reason?: string; [key: string]: unknown } | null;
  validation_messages: string[];
}

// ---------------------------------------------------------------------
// Client-Side In-Flight Deduplication & Memory Cache Layer
// ---------------------------------------------------------------------

interface ClientCacheEntry<T> {
  data: T;
  expiresAt: number;
}

const clientCache = new Map<string, ClientCacheEntry<any>>();
const inFlightRequests = new Map<string, Promise<any>>();
export const DEFAULT_CLIENT_CACHE_TTL_MS = 25_000; // 25 seconds for idempotent GET reads

export const clientCacheMetrics = {
  hits: 0,
  misses: 0,
  deduplications: 0,
  invalidations: 0,
};

export function getClientCacheStats() {
  const total = clientCacheMetrics.hits + clientCacheMetrics.misses;
  const hitRatio = total > 0 ? Number(((clientCacheMetrics.hits / total) * 100).toFixed(2)) : 0;
  return {
    ...clientCacheMetrics,
    totalLookups: total,
    hitRatioPercent: hitRatio,
    activeEntries: clientCache.size,
    pendingInFlight: inFlightRequests.size,
  };
}

export function invalidateClientCache(pattern?: string) {
  clientCacheMetrics.invalidations++;
  if (!pattern) {
    clientCache.clear();
    return;
  }
  const clean = pattern.toLowerCase();
  for (const key of Array.from(clientCache.keys())) {
    if (key.toLowerCase().includes(clean)) {
      clientCache.delete(key);
    }
  }
}

export function clearClientCache() {
  clientCache.clear();
  inFlightRequests.clear();
}

export function getClientCacheTtlForEndpoint(endpoint: string): number {
  const ep = endpoint.toLowerCase();
  if (ep.includes('/departments') || ep.includes('/rooms') || ep.includes('/labs') || ep.includes('/sections')) {
    return 60_000;
  }
  if (ep.includes('/subjects') || ep.includes('/fixed-classrooms')) {
    return 45_000;
  }
  if (ep.includes('/timetables') || ep.includes('/timetable-slots') || ep.includes('/workload-records') || ep.includes('/preferences')) {
    return 15_000;
  }
  return DEFAULT_CLIENT_CACHE_TTL_MS;
}

function getInvalidationPatternsForEndpoint(endpoint: string): string[] {
  const ep = endpoint.toLowerCase();
  if (ep.includes('/faculty')) return ['/faculty', '/workload-records', '/allotments', '/timetables', '/dean-verification'];
  if (ep.includes('/subjects')) return ['/subjects', '/allotments', '/timetables', '/dean-verification'];
  if (ep.includes('/allotments')) return ['/allotments', '/workload-records', '/timetables', '/dean-verification'];
  if (ep.includes('/timetables') || ep.includes('/timetable-slots')) return ['/timetables', '/timetable-slots', '/workload-records', '/dean-verification'];
  if (ep.includes('/rooms')) return ['/rooms', '/dean-verification'];
  if (ep.includes('/labs')) return ['/labs', '/dean-verification'];
  if (ep.includes('/fixed-classrooms')) return ['/fixed-classrooms', '/dean-verification'];
  if (ep.includes('/sections')) return ['/sections'];
  if (ep.includes('/preferences')) return ['/preferences', '/constraints'];
  if (ep.includes('/departments')) return ['/departments', '/dean-verification'];
  if (ep.includes('/constraints')) return ['/constraints'];
  return [];
}

let activeTokenGetter: ((forceRefresh?: boolean) => Promise<string | null>) | null = null;
let cachedInMemoryToken: string | null = null;
let activeRoleGetter: (() => string | null) | null = null;
let cachedActiveRole: string | null = null;

export function registerAuthTokenGetter(getter: ((forceRefresh?: boolean) => Promise<string | null>) | null) {
  activeTokenGetter = getter;
}

export function setInMemoryAuthToken(token: string | null) {
  cachedInMemoryToken = token;
}

export function registerActiveRoleGetter(getter: (() => string | null) | null) {
  activeRoleGetter = getter;
}

export function setActiveRole(role: string | null) {
  cachedActiveRole = role;
  if (typeof window !== 'undefined') {
    if (role) {
      window.sessionStorage.setItem('aqs_active_role', role);
    } else {
      window.sessionStorage.removeItem('aqs_active_role');
    }
  }
}

export function getActiveRole(): string | null {
  if (activeRoleGetter) {
    try {
      const r = activeRoleGetter();
      if (r) return r;
    } catch {
      // Fall through
    }
  }
  if (cachedActiveRole) return cachedActiveRole;
  if (typeof window !== 'undefined') {
    return window.sessionStorage.getItem('aqs_active_role');
  }
  return null;
}

export async function getActiveBearerToken(forceRefresh = false): Promise<string | null> {
  if (activeTokenGetter) {
    try {
      const liveToken = await activeTokenGetter(forceRefresh);
      if (liveToken) {
        cachedInMemoryToken = liveToken;
        if (typeof window !== 'undefined') {
          window.sessionStorage.setItem('aqs_auth_token', liveToken);
        }
        return liveToken;
      }
    } catch {
      // Fall through to cached token
    }
  }
  if (!forceRefresh && cachedInMemoryToken) return cachedInMemoryToken;
  if (!forceRefresh && typeof window !== 'undefined') {
    return window.sessionStorage.getItem('aqs_auth_token') || window.localStorage.getItem('aqs_auth_token');
  }
  return null;
}

async function rawFetch<T>(endpoint: string, options: ApiFetchOptions = {}): Promise<T> {
  const url = `${API_BASE_URL}${endpoint.startsWith('/') ? endpoint : `/${endpoint}`}`;
  const headers = new Headers(options.headers || {});

  if (!headers.has('Content-Type') && !(options.body instanceof FormData)) {
    headers.set('Content-Type', 'application/json');
  }

  if (!headers.has('Authorization')) {
    const token = await getActiveBearerToken();
    if (token) {
      headers.set('Authorization', `Bearer ${token}`);
    }
  }

  if (!headers.has('X-AQS-Active-Role')) {
    const activeRole = getActiveRole();
    if (activeRole) {
      headers.set('X-AQS-Active-Role', activeRole);
    }
  }

  let timeoutId: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | undefined;
  let timedOut = false;

  if (options.timeoutMs && options.timeoutMs > 0) {
    controller = new AbortController();
    if (options.signal) {
      if (options.signal.aborted) {
        controller.abort();
      } else {
        options.signal.addEventListener('abort', () => controller?.abort(), { once: true });
      }
    }
    timeoutId = setTimeout(() => {
      timedOut = true;
      controller?.abort();
    }, options.timeoutMs);
  }

  let response: Response;
  try {
    response = await fetch(url, {
      ...options,
      headers,
      signal: controller ? controller.signal : options.signal,
    });
  } catch (err: any) {
    if (timedOut || (err?.name === 'AbortError' && options.timeoutMs)) {
      const secs = Math.round((options.timeoutMs || 90000) / 1000);
      throw new Error(
        `Timetable generation timed out after ${secs} seconds. The server may still be finishing; please check before retrying.`
      );
    }
    throw err;
  } finally {
    if (timeoutId !== undefined) {
      clearTimeout(timeoutId);
    }
  }

  if (!response.ok) {
    if (response.status === 401) {
      // Attempt transparent token refresh and retry once for protected endpoints
      if (!options._isRetry && activeTokenGetter) {
        try {
          const freshToken = await getActiveBearerToken(true);
          if (freshToken) {
            const retryHeaders = new Headers(options.headers || {});
            retryHeaders.set('Authorization', `Bearer ${freshToken}`);
            return await rawFetch<T>(endpoint, {
              ...options,
              headers: retryHeaders,
              _isRetry: true,
            });
          }
        } catch {
          // Token refresh failed, continue to standard session invalidation
        }
      }
      setInMemoryAuthToken(null);
      if (typeof window !== 'undefined') {
        window.sessionStorage.removeItem('aqs_auth_token');
      }
    }
    let errorDetail = `API Error ${response.status}: ${response.statusText}`;
    try {
      const errJson = await response.json();
      if (errJson.detail) {
        errorDetail = typeof errJson.detail === 'string' ? errJson.detail : JSON.stringify(errJson.detail);
      }
    } catch {
      // Ignore JSON parse errors
    }
    throw new Error(errorDetail);
  }

  if (response.status === 204) {
    return {} as T;
  }

  return response.json();
}

/**
 * Standard fetch wrapper that attaches verified Firebase ID Bearer credentials,
 * transparently deduplicates in-flight concurrent requests, caches idempotent GET
 * reads in memory, and purges stale caches on resource mutations.
 */
export async function apiRequest<T>(endpoint: string, options: ApiFetchOptions = {}): Promise<T> {
  const method = (options.method || 'GET').toUpperCase();
  const isGet = method === 'GET' && !options.body;

  // Handle mutations (POST, PUT, DELETE, PATCH): execute and invalidate matching cache domains
  if (!isGet) {
    const result = await rawFetch<T>(endpoint, options);
    const patterns = getInvalidationPatternsForEndpoint(endpoint);
    for (const pat of patterns) {
      invalidateClientCache(pat);
    }
    return result;
  }

  // Handle GET requests: check client cache first
  const cacheKey = `${endpoint}::${getActiveRole() || ''}`;

  if (!options.bypassCache) {
    const cached = clientCache.get(cacheKey);
    if (cached) {
      if (Date.now() < cached.expiresAt) {
        clientCacheMetrics.hits++;
        return Promise.resolve(cached.data);
      }
      clientCache.delete(cacheKey);
    }
    clientCacheMetrics.misses++;

    // Check in-flight concurrent deduplication
    const existingFlight = inFlightRequests.get(cacheKey);
    if (existingFlight) {
      clientCacheMetrics.deduplications++;
      return existingFlight as Promise<T>;
    }
  }

  // Initiate new network fetch with in-flight deduplication tracking
  const flightPromise = (async () => {
    try {
      const data = await rawFetch<T>(endpoint, options);
      if (!options.bypassCache) {
        const domainTtl = getClientCacheTtlForEndpoint(endpoint);
        clientCache.set(cacheKey, {
          data,
          expiresAt: Date.now() + domainTtl,
        });
      }
      return data;
    } finally {
      inFlightRequests.delete(cacheKey);
    }
  })();

  inFlightRequests.set(cacheKey, flightPromise);
  return flightPromise;
}

// =====================================================================
// Domain API Functions
// =====================================================================

export interface TimetableDraftPlacement {
  id?: string;
  day: string;
  start_period: number;
  duration?: number;
  subject_id?: string;
  subject_code?: string;
  subject_name?: string;
  subject_title?: string;
  faculty_id?: string;
  co_faculty_ids?: string[];
  faculty_name?: string;
  room?: string;
  room_id?: string;
  lab_id?: string;
  is_locked?: boolean;
  is_practical?: boolean;
  is_lab?: boolean;
  batch?: string;
  lock_reason?: string;
}

export interface TimetableDraftPayload {
  timetable_id: string;
  academic_year?: string;
  semester: number;
  semester_type?: string;
  department_id?: string | null;
  section: string;
  cycle?: string;
  status?: string;
  placements: TimetableDraftPlacement[];
}

export const aqsApi = {
  // System & Excel Import
  getSystemInfo: () => apiRequest<any>('/system/info'),
  inspectExcel: () => apiRequest<any>('/system/excel-inspect', { role: 'admin' }),
  importExcel: (dryRun: boolean = true, overwrite: boolean = false) =>
    apiRequest<any>('/system/import-excel', {
      method: 'POST',
      body: JSON.stringify({ dry_run: dryRun, overwrite_existing: overwrite }),
      role: 'admin',
    }),

  // Departments
  getDepartments: (category?: string) => {
    const q = category ? `?category=${encodeURIComponent(category)}` : '';
    return apiRequest<any[]>(`/departments${q}`);
  },

  // Faculty
  getFaculty: (departmentId?: string, limit: number = 500, includeCrossDepartment: boolean = false) => {
    const params = new URLSearchParams();
    if (departmentId) params.append('department_id', departmentId);
    if (limit) params.append('limit', limit.toString());
    if (includeCrossDepartment) params.append('include_cross_department', 'true');
    const q = params.toString() ? `?${params.toString()}` : '';
    return apiRequest<any[]>(`/faculty${q}`, { role: 'admin' });
  },
  createFaculty: (payload: any) =>
    apiRequest<any>('/faculty/', {
      method: 'POST',
      body: JSON.stringify(payload),
      role: 'coordinator',
    }),
  updateFaculty: (id: string, payload: any) =>
    apiRequest<any>(`/faculty/${id}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
      role: 'coordinator',
    }),
  deleteFaculty: (id: string) =>
    apiRequest<any>(`/faculty/${id}`, {
      method: 'DELETE',
      role: 'admin',
    }),
  provisionFacultyLogin: (facultyId: string, enableLogin: boolean = true, password?: string) =>
    apiRequest<any>(`/faculty/${facultyId}/provision-login`, {
      method: 'POST',
      body: JSON.stringify({ enable_login: enableLogin, password: password || '123456' }),
      role: 'coordinator',
    }),

  // Subjects
  getSubjects: (arg1?: string | { departmentId?: string; semester?: number; limit?: number }, arg2?: number) => {
    const params = new URLSearchParams();
    if (typeof arg1 === 'object' && arg1 !== null) {
      if (arg1.departmentId) params.append('department_id', arg1.departmentId);
      if (arg1.semester) params.append('semester', arg1.semester.toString());
      params.append('limit', String(arg1.limit || 1000));
    } else {
      if (arg1) params.append('department_id', arg1);
      if (arg2) params.append('semester', arg2.toString());
      params.append('limit', '1000');
    }
    const q = params.toString() ? `?${params.toString()}` : '';
    return apiRequest<any[]>(`/subjects${q}`, { role: 'admin' });
  },
  createSubject: (payload: any, role: string = 'coordinator') =>
    apiRequest<any>('/subjects/', {
      method: 'POST',
      body: JSON.stringify(payload),
      role,
    }),
  updateSubject: (id: string, payload: any, role: string = 'coordinator') =>
    apiRequest<any>(`/subjects/${id}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
      role,
    }),
  deleteSubject: (id: string, role: string = 'coordinator') =>
    apiRequest<any>(`/subjects/${id}`, {
      method: 'DELETE',
      role,
    }),

  // Rooms and Labs
  getRooms: (params?: { roomType?: string; departmentId?: string; ownershipType?: string; isActive?: boolean; isAvailable?: boolean }) => {
    const query = new URLSearchParams();
    if (params?.roomType) query.append('room_type', params.roomType);
    if (params?.departmentId) query.append('department_id', params.departmentId);
    if (params?.ownershipType) query.append('ownership_type', params.ownershipType);
    if (params?.isActive !== undefined) query.append('is_active', String(params.isActive));
    if (params?.isAvailable !== undefined) query.append('is_available', String(params.isAvailable));
    const q = query.toString() ? `?${query.toString()}` : '';
    return apiRequest<any[]>(`/rooms${q}`, { role: 'admin' });
  },
  getEligibleRooms: (params?: { departmentId?: string; isLab?: boolean }) => {
    const query = new URLSearchParams();
    if (params?.departmentId) query.append('department_id', params.departmentId);
    if (params?.isLab !== undefined) query.append('is_lab', String(params.isLab));
    const q = query.toString() ? `?${query.toString()}` : '';
    return apiRequest<any[]>(`/rooms/eligible${q}`, { role: 'admin' });
  },
  createRoom: (payload: any, role: string = 'admin') =>
    apiRequest<any>('/rooms/', {
      method: 'POST',
      body: JSON.stringify(payload),
      role,
    }),
  updateRoom: (id: string, updates: any, role: string = 'admin') =>
    apiRequest<any>(`/rooms/${id}`, {
      method: 'PUT',
      body: JSON.stringify(updates),
      role,
    }),
  toggleRoomActive: (id: string, role: string = 'admin') =>
    apiRequest<any>(`/rooms/${id}/toggle-active`, {
      method: 'POST',
      role,
    }),
  deleteRoom: (id: string, role: string = 'admin') =>
    apiRequest<void>(`/rooms/${id}`, {
      method: 'DELETE',
      role,
    }),
  checkRoomClash: (params: { roomId: string; day: string; period: number; duration?: number; excludeSlotId?: string }) => {
    const query = new URLSearchParams();
    query.append('room_id', params.roomId);
    query.append('day', params.day);
    query.append('period', String(params.period));
    if (params.duration) query.append('duration', String(params.duration));
    if (params.excludeSlotId) query.append('exclude_slot_id', params.excludeSlotId);
    return apiRequest<{ has_clash: boolean; conflict?: any; message: string }>(`/rooms/check-clash?${query.toString()}`, { role: 'admin' });
  },
  importClassrooms: (dryRun: boolean = false, role: string = 'admin') =>
    apiRequest<any>(`/rooms/import-classrooms?dry_run=${dryRun}`, {
      method: 'POST',
      role,
    }),
  getLabs: (departmentId?: string) => {
    const q = departmentId ? `?department_id=${encodeURIComponent(departmentId)}` : '';
    return apiRequest<any[]>(`/labs${q}`, { role: 'admin' });
  },

  // Allotments
  getAllotments: (params?: { academicYear?: string; departmentId?: string; semester?: number; section?: string; limit?: number }) => {
    const query = new URLSearchParams();
    if (params?.academicYear) query.append('academic_year', params.academicYear);
    if (params?.departmentId) query.append('department_id', params.departmentId);
    if (params?.semester) query.append('semester', params.semester.toString());
    if (params?.section) query.append('section', params.section);
    query.append('limit', String(params?.limit || 1000));
    const q = query.toString() ? `?${query.toString()}` : '';
    return apiRequest<any[]>(`/allotments${q}`, { role: 'admin' });
  },
  createAllotment: (payload: any, role: string = 'coordinator') =>
    apiRequest<any>('/allotments/', {
      method: 'POST',
      body: JSON.stringify(payload),
      role,
    }),
  upsertAllotment: (payload: any, role: string = 'coordinator') =>
    apiRequest<any>('/allotments/upsert', {
      method: 'PUT',
      body: JSON.stringify(payload),
      role,
    }),
  updateAllotment: (id: string, payload: any, role: string = 'coordinator') =>
    apiRequest<any>(`/allotments/${id}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
      role,
    }),
  deleteAllotment: (id: string, role: string = 'admin') =>
    apiRequest<any>(`/allotments/${id}`, {
      method: 'DELETE',
      role,
    }),

  // Workload Records
  getWorkloadRecords: (academicYear?: string, facultyId?: string) => {
    const query = new URLSearchParams();
    if (academicYear) query.append('academic_year', academicYear);
    if (facultyId) query.append('faculty_id', facultyId);
    const q = query.toString() ? `?${query.toString()}` : '';
    return apiRequest<any[]>(`/workload-records${q}`, { role: 'admin' });
  },

  // Preferences
  getPreferences: (departmentId?: string, academicYear?: string, semester?: number) => {
    const params = new URLSearchParams();
    if (departmentId) params.append('department_id', departmentId);
    if (academicYear) params.append('academic_year', academicYear);
    if (semester !== undefined) params.append('semester', String(semester));
    const q = params.toString() ? `?${params.toString()}` : '';
    return apiRequest<any[]>(`/preferences${q}`, { role: 'hod' });
  },
  getMyPreferences: (academicYear?: string, semester?: number) => {
    const params = new URLSearchParams();
    if (academicYear) params.append('academic_year', academicYear);
    if (semester !== undefined) params.append('semester', String(semester));
    const q = params.toString() ? `?${params.toString()}` : '';
    return apiRequest<any | null>(`/preferences/my${q}`, { role: 'faculty' });
  },
  submitPreferences: (payload: {
    department_id: string;
    academic_year: string;
    semester: number;
    preferences: Array<{ subject_id: string; preference_rank: number }>;
  }) =>
    apiRequest<any>('/preferences/submit', {
      method: 'POST',
      body: JSON.stringify(payload),
      role: 'faculty',
    }),
  reviewPreference: (
    id: string,
    payload: {
      status: string;
      hod_comments?: string;
      hod_modified_preferences?: Array<{ subject_id: string; preference_rank: number }>;
    }
  ) =>
    apiRequest<any>(`/preferences/${id}/hod-review`, {
      method: 'PUT',
      body: JSON.stringify(payload),
      role: 'hod',
    }),
  getPreferenceHistory: (id: string) =>
    apiRequest<any>(`/preferences/${id}/history`, { role: 'faculty' }),
  finalizePreference: (id: string, finalizedBy?: string) =>
    apiRequest<any>(`/preferences/${id}/finalize`, {
      method: 'POST',
      body: JSON.stringify({ finalized_by: finalizedBy }),
      role: 'hod',
    }),
  getFinalizedPreferences: (departmentId: string, academicYear: string, semester: number) => {
    const q = `?department_id=${encodeURIComponent(departmentId)}&academic_year=${encodeURIComponent(academicYear)}&semester=${semester}`;
    return apiRequest<any[]>(`/preferences/coordinator/finalized${q}`, { role: 'coordinator' });
  },

  // Sections
  getSections: (departmentId?: string, studentYear?: string) => {
    const params = new URLSearchParams();
    if (departmentId) params.append('department_id', departmentId);
    if (studentYear) params.append('student_year', studentYear);
    const q = params.toString() ? `?${params.toString()}` : '';
    return apiRequest<any[]>(`/sections${q}`, { role: 'admin' });
  },
  updateSection: (id: string, payload: { cycle?: string | null; stream?: string | null; student_count?: number }) =>
    apiRequest<any>(`/sections/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
      role: 'coordinator',
    }),
  getUnmappedSections: (departmentId?: string, academicYear?: string) => {
    const params = new URLSearchParams();
    if (departmentId) params.append('department_id', departmentId);
    if (academicYear) params.append('academic_year', academicYear);
    const q = params.toString() ? `?${params.toString()}` : '';
    return apiRequest<any>(`/sections/audit/unmapped${q}`, { role: 'coordinator' });
  },

  // Timetables & CP-SAT Generator
  getTimetables: (departmentId?: string, semester?: number, section?: string) => {
    const params = new URLSearchParams();
    if (departmentId) params.append('department_id', departmentId);
    if (semester !== undefined) params.append('semester', String(semester));
    if (section) params.append('section', section);
    const q = params.toString() ? `?${params.toString()}` : '';
    return apiRequest<any[]>(`/timetables${q}`, { role: 'admin' });
  },
  getTimetableSlots: (paramsOrTimetableId?: string | { timetable_id?: string; limit?: number }, limit?: number) => {
    const params = new URLSearchParams();
    if (typeof paramsOrTimetableId === 'string') {
      if (paramsOrTimetableId) params.append('timetable_id', paramsOrTimetableId);
      if (limit) params.append('limit', String(limit));
    } else if (paramsOrTimetableId && typeof paramsOrTimetableId === 'object') {
      if (paramsOrTimetableId.timetable_id) params.append('timetable_id', paramsOrTimetableId.timetable_id);
      if (paramsOrTimetableId.limit) params.append('limit', String(paramsOrTimetableId.limit));
    }
    const q = params.toString() ? `?${params.toString()}` : '';
    return apiRequest<any[]>(`/timetable-slots${q}`, { role: 'admin' });
  },
  generateTimetable: (payload: {
    academic_year?: string;
    semester: number;
    department_id?: string | null;
    section: string;
    student_count?: number;
    batch_count?: number;
    periods_per_day?: number;
    lunch_period?: number;
    subject_ids?: string[];
  }) =>
    apiRequest<TimetableGenerationResponse>('/timetables/generate', {
      method: 'POST',
      body: JSON.stringify({
        academic_year: payload.academic_year || '2026-2027',
        semester: payload.semester,
        department_id: payload.department_id,
        section: payload.section,
        student_count: payload.student_count || 60,
        batch_count: payload.batch_count || 2,
        periods_per_day: payload.periods_per_day || 7,
        lunch_period: payload.lunch_period || 5,
        ...(payload.subject_ids ? { subject_ids: payload.subject_ids } : {}),
      }),
      role: 'coordinator',
      timeoutMs: 90_000,
    }),

  validateTimetable: (timetableId: string) =>
    apiRequest<any>(`/timetables/${timetableId}/validate`, {
      method: 'POST',
      role: 'coordinator',
    }),

  getFacultyTimetable: (facultyId: string) =>
    apiRequest<any[]>(`/timetables/faculty/${encodeURIComponent(facultyId)}`),

  getDepartmentTimetables: (departmentId: string, academicYear?: string) => {
    const q = academicYear ? `?academic_year=${encodeURIComponent(academicYear)}` : '';
    return apiRequest<any[]>(`/timetables/department/${encodeURIComponent(departmentId)}${q}`);
  },

  createTimetable: (payload: any) =>
    apiRequest<any>('/timetables/', {
      method: 'POST',
      body: JSON.stringify(payload),
      role: 'coordinator',
    }),

  saveTimetableDraft: (payload: TimetableDraftPayload) =>
    apiRequest<any>('/timetables/draft', {
      method: 'POST',
      body: JSON.stringify(payload),
      role: 'coordinator',
    }),

  updateTimetable: (id: string, payload: any) =>
    apiRequest<any>(`/timetables/${id}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
      role: 'coordinator',
    }),

  publishTimetable: (id: string) =>
    apiRequest<any>(`/timetables/${id}`, {
      method: 'PUT',
      body: JSON.stringify({ status: 'PUBLISHED' }),
      role: 'coordinator',
    }),

  deleteTimetable: (id: string) =>
    apiRequest<any>(`/timetables/${id}`, {
      method: 'DELETE',
      role: 'coordinator',
    }),

  // Fixed Classrooms
  getFixedClassrooms: (params?: { departmentId?: string; academicYear?: string; semester?: number; section?: string }) => {
    const query = new URLSearchParams();
    if (params?.departmentId) query.append('department_id', params.departmentId);
    if (params?.academicYear) query.append('academic_year', params.academicYear);
    if (params?.semester) query.append('semester', params.semester.toString());
    if (params?.section) query.append('section', params.section);
    const q = query.toString() ? `?${query.toString()}` : '';
    return apiRequest<any[]>(`/fixed-classrooms${q}`, { role: 'admin' });
  },

  updateFixedClassroom: (id: string, updates: any) =>
    apiRequest<any>(`/fixed-classrooms/${id}`, {
      method: 'PUT',
      body: JSON.stringify(updates),
      role: 'coordinator',
    }),

  // Authentication & Identity
  getAuthenticatedMe: (bearerToken?: string, activeRole?: string) => {
    const headers: Record<string, string> = {};
    if (bearerToken) {
      headers['Authorization'] = `Bearer ${bearerToken}`;
    }
    if (activeRole) {
      headers['X-AQS-Active-Role'] = activeRole;
    }
    return apiRequest<{
      uid: string;
      email: string;
      display_name: string;
      role: string;
      department_id: string | null;
      department_code: string | null;
      department_name: string | null;
      is_active: boolean;
      assigned_roles: string[];
      portal_view?: string;
    }>('/auth/me', { headers, bypassCache: true });
  },

  validateSelectedRole: (selectedRole: string, bearerToken?: string) => {
    const headers: Record<string, string> = {
      'X-AQS-Active-Role': selectedRole,
    };
    if (bearerToken) {
      headers['Authorization'] = `Bearer ${bearerToken}`;
    }
    return apiRequest<{
      uid: string;
      email: string;
      display_name: string;
      active_role: string;
      department_id: string | null;
      department_code: string | null;
      department_name: string | null;
      is_active: boolean;
      assigned_roles: string[];
      portal_view: string;
      message: string;
    }>('/auth/validate-role', {
      method: 'POST',
      body: JSON.stringify({ selected_role: selectedRole }),
      headers,
    });
  },

  // Soft Constraints & Natural Language Scheduling Preferences
  getSoftConstraints: (departmentId?: string, category?: string) => {
    const q = new URLSearchParams();
    if (departmentId) q.append('department_id', departmentId);
    if (category) q.append('category', category);
    const qs = q.toString() ? `?${q.toString()}` : '';
    return apiRequest<SoftConstraint[]>(`/constraints${qs}`, { role: 'coordinator' });
  },

  createSoftConstraint: (payload: Partial<SoftConstraint>) =>
    apiRequest<SoftConstraint>('/constraints/', {
      method: 'POST',
      body: JSON.stringify(payload),
      role: 'coordinator',
    }),

  updateSoftConstraint: (id: string, payload: Partial<SoftConstraint>) =>
    apiRequest<SoftConstraint>(`/constraints/${id}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
      role: 'coordinator',
    }),

  toggleSoftConstraint: (id: string) =>
    apiRequest<SoftConstraint>(`/constraints/${id}/toggle`, {
      method: 'POST',
      role: 'coordinator',
    }),

  deleteSoftConstraint: (id: string) =>
    apiRequest<void>(`/constraints/${id}`, {
      method: 'DELETE',
      role: 'coordinator',
    }),

  parseConstraintInstruction: (instruction: string, departmentId?: string) =>
    apiRequest<ConstraintPreviewResponse>('/constraints/parse-instruction', {
      method: 'POST',
      body: JSON.stringify({ instruction, department_id: departmentId }),
      role: 'coordinator',
      bypassCache: true,
    }),

  applyConstraintOperation: (payload: any) =>
    apiRequest<any>('/constraints/apply', {
      method: 'POST',
      body: JSON.stringify(payload),
      role: 'coordinator',
    }),

  revertConstraintOperation: () =>
    apiRequest<any>('/constraints/revert', {
      method: 'POST',
      role: 'coordinator',
    }),

  getConstraintCatalogue: () =>
    apiRequest<{
      supported_soft_constraints: any[];
      protected_hard_constraints: any[];
    }>('/constraints/catalogue', { role: 'coordinator' }),

  getConstraintAuditHistory: (scopeType?: string, scopeId?: string, limit: number = 50) => {
    const q = new URLSearchParams();
    if (scopeType) q.append('scope_type', scopeType);
    if (scopeId) q.append('scope_id', scopeId);
    q.append('limit', limit.toString());
    return apiRequest<any[]>(`/constraints/history?${q.toString()}`, { role: 'coordinator', bypassCache: true });
  },

  // Read-only Dean Final Timetable Visualization & Verification
  getDeanVerificationSnapshot: (params?: {
    academicYear?: string;
    semester?: number;
    departmentId?: string;
    section?: string;
  }) => {
    const q = new URLSearchParams();
    if (params?.academicYear) q.append('academic_year', params.academicYear);
    if (params?.semester !== undefined) q.append('semester', params.semester.toString());
    if (params?.departmentId) q.append('department_id', params.departmentId);
    if (params?.section) q.append('section', params.section);
    const qs = q.toString() ? `?${q.toString()}` : '';
    return apiRequest<DeanVerificationSnapshot>(`/dean-verification/snapshot${qs}`, {
      role: 'admin',
      bypassCache: true,
    });
  },
};

export interface DeanVerificationSummary {
  finalized_timetables_count: number;
  departments_represented_count: number;
  faculty_represented_count: number;
  classrooms_utilized_count: number;
  labs_utilized_count: number;
  total_scheduled_periods: number;
  total_slot_records: number;
}

export interface DeanVerificationSlot {
  id: string;
  timetable_id: string;
  academic_year: string;
  semester: number | null;
  semester_type: string;
  department_id: string;
  department_name: string;
  department_code: string;
  cycle?: string | null;
  section: string;
  day: string | null;
  raw_day?: string | null;
  period: number | null;
  duration: number;
  subject_id?: string | null;
  subject_exists: boolean;
  subject_code: string;
  subject_name: string;
  faculty_id?: string | null;
  faculty_exists: boolean;
  faculty_name: string;
  faculty_department_id?: string | null;
  faculty_department_name?: string | null;
  room_id?: string | null;
  lab_id?: string | null;
  facility_id?: string | null;
  facility_exists: boolean;
  facility_name: string;
  facility_type: 'CLASSROOM' | 'LABORATORY' | string;
  batch?: string | null;
  is_lab: boolean;
  is_locked: boolean;
}

export interface DeanVerificationTimetable {
  id: string;
  academic_year: string;
  semester: number | null;
  semester_type: string;
  department_id: string;
  department_name: string;
  department_code: string;
  cycle?: string | null;
  section: string;
  status: string;
  updated_at?: string | null;
  fixed_classroom_id?: string | null;
  slot_count: number;
  slots: DeanVerificationSlot[];
}

export interface DeanVerificationFacultySchedule {
  faculty_id: string;
  name: string;
  designation: string;
  department_id: string;
  department_name: string;
  email?: string | null;
  scheduled_periods_count: number;
  slots: DeanVerificationSlot[];
  workload: {
    faculty_id: string;
    designation: string;
    max_allowed_hours: number;
    min_target_hours: number;
    total_theory_hours: number;
    total_lab_hours: number;
    total_hours: number;
    teaching_workload: number;
    institutional_duty_workload: number;
    total_recognized_workload: number;
    timetable_occupied_periods: number;
    target_teaching_workload: number;
    teaching_reduction_hours: number;
    is_overloaded: boolean;
    is_underloaded: boolean;
  };
}

export interface DeanVerificationFacilityUtilization {
  facility_id: string;
  name: string;
  room_number: string;
  facility_type: 'CLASSROOM' | 'LABORATORY' | string;
  department_id: string;
  department_name: string;
  capacity?: number | null;
  ownership_type?: string | null;
  availability_status?: string | null;
  occupied_slot_count: number;
  occupied_period_count: number;
  total_weekly_periods: number;
  occupied_slots: DeanVerificationSlot[];
  occupied_periods_by_day: Record<string, number[]>;
  available_periods_by_day: Record<string, number[]>;
}

export interface DeanVerificationConflict {
  category: 'FACULTY_CONFLICT' | 'CLASSROOM_CONFLICT' | 'LABORATORY_CONFLICT' | string;
  severity: string;
  entity_id: string;
  entity_name: string;
  day: string;
  period: number;
  includes_lab_overlap: boolean;
  timetable_ids: string[];
  message: string;
}

export interface DeanVerificationConsistencyIssue {
  category: string;
  severity: string;
  timetable_id: string;
  slot_id?: string | null;
  day?: string | null;
  period?: number | null;
  department_name: string;
  section: string;
  message: string;
}

export interface DeanVerificationReport {
  overall_status: 'VERIFIED_CLEAN' | 'WARNINGS_ONLY' | 'CONFLICTS_DETECTED' | string;
  summary: {
    total_conflicts: number;
    faculty_conflicts: number;
    classroom_conflicts: number;
    laboratory_conflicts: number;
    total_consistency_issues: number;
    missing_subject_count: number;
    missing_faculty_count: number;
    missing_facility_count: number;
    incomplete_entry_count: number;
    inconsistent_batch_count: number;
  };
  conflicts: DeanVerificationConflict[];
  consistency_issues: DeanVerificationConsistencyIssue[];
}

export interface DeanVerificationSnapshot {
  summary: DeanVerificationSummary;
  filters: {
    academic_years: string[];
    semesters: number[];
    departments: { id: string; name: string; code: string }[];
    sections: string[];
  };
  timetables: DeanVerificationTimetable[];
  faculty_schedules: DeanVerificationFacultySchedule[];
  facility_utilization: DeanVerificationFacilityUtilization[];
  verification_report: DeanVerificationReport;
}

export interface SoftConstraint {
  id: string;
  name: string;
  description?: string;
  category: string;
  scope_type: 'INSTITUTION' | 'BASIC_SCIENCE' | 'DEPARTMENT' | 'FACULTY' | 'ROOM' | string;
  scope_id: string;
  weight: number;
  priority: number;
  is_enabled: boolean;
  parameters: Record<string, any>;
  rule_type: string;
  created_by?: string;
  created_at?: string;
  updated_at?: string;
}

export interface ConstraintPreviewResponse {
  operation: string;
  target_rule_type?: string;
  rule_type?: string;
  constraint_id?: string;
  category?: string;
  rule_name?: string;
  name?: string;
  description?: string;
  weight?: number;
  current_weight?: number;
  requested_weight?: number;
  priority?: number;
  scope_type?: string;
  scope_id?: string;
  parameters?: Record<string, any>;
  target_id?: string;
  explanation: string;
  is_safe: boolean;
  safety_message?: string;
  rejection_reason?: string;
  confidence_score?: number;
  requires_confirmation?: boolean;
  requires_clarification?: boolean;
  is_supported?: boolean;
  intent?: string;
  additional_constraints?: ConstraintPreviewResponse[];
  rejected_constraints?: Array<Record<string, any>>;
}
