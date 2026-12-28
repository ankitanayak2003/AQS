"""
Firebase Admin SDK and Cloud Firestore Initialization Module.

Safely handles Firebase configuration without crashing if credentials are
missing or invalid, and reports true connection status to health checks.
"""

import json
import logging
from typing import Optional, Dict, Any
from pathlib import Path

import firebase_admin
from firebase_admin import credentials, firestore
from app.core.config import settings

logger = logging.getLogger("faculty_timetable.firebase")


class FirebaseManager:
    """Manages Firebase Admin SDK and Cloud Firestore client lifecycle."""

    def __init__(self):
        self._app: Optional[firebase_admin.App] = None
        self._db: Optional[firestore.Client] = None
        self._is_initialized: bool = False
        self._status_message: str = "Uninitialized"
        self._project_id: Optional[str] = None

    @property
    def is_initialized(self) -> bool:
        """Returns True only if Firebase Admin SDK and Firestore client are active."""
        return self._is_initialized

    @property
    def status_message(self) -> str:
        """Human-readable explanation of the current Firebase connection status."""
        return self._status_message

    @property
    def project_id(self) -> Optional[str]:
        return self._project_id

    def initialize(self) -> bool:
        """
        Attempts to initialize Firebase Admin SDK using service account credentials.
        Priority:
        1. FIREBASE_CREDENTIALS_JSON (serverless / Vercel production)
        2. FIREBASE_CREDENTIALS_PATH (local development file)
        Never crashes the application if credentials are not configured or invalid
        (production startup enforcement is handled in main.py lifespan).
        """
        if self._is_initialized:
            return True

        raw_json = (getattr(settings, "FIREBASE_CREDENTIALS_JSON", None) or "").strip()
        cred: Optional[credentials.Certificate] = None

        if raw_json:
            try:
                cred_dict = json.loads(raw_json)
                if not isinstance(cred_dict, dict):
                    raise ValueError("Service account JSON must be a JSON object.")
                required_keys = ("type", "project_id", "private_key", "client_email")
                missing = [k for k in required_keys if not cred_dict.get(k)]
                if missing:
                    raise ValueError(
                        f"Service account JSON is missing required field(s): {', '.join(missing)}."
                    )
                if (
                    settings.FIREBASE_PROJECT_ID
                    and str(cred_dict.get("project_id")).strip() != str(settings.FIREBASE_PROJECT_ID).strip()
                ):
                    raise ValueError(
                        "FIREBASE_CREDENTIALS_JSON project_id does not match FIREBASE_PROJECT_ID."
                    )
                logger.info("Attempting Firebase Admin SDK initialization from FIREBASE_CREDENTIALS_JSON")
                cred = credentials.Certificate(cred_dict)
            except json.JSONDecodeError:
                self._is_initialized = False
                self._db = None
                self._status_message = (
                    "Firebase initialization failed: FIREBASE_CREDENTIALS_JSON is not valid JSON."
                )
                logger.error(self._status_message)
                return False
            except ValueError as exc:
                self._is_initialized = False
                self._db = None
                self._status_message = f"Firebase initialization failed: {str(exc)}"
                logger.error(self._status_message)
                return False
            except Exception as exc:
                self._is_initialized = False
                self._db = None
                self._status_message = (
                    f"Firebase initialization failed from FIREBASE_CREDENTIALS_JSON ({type(exc).__name__})."
                )
                logger.error(self._status_message)
                return False
        else:
            cred_path = settings.resolved_firebase_credentials_path

            # Step 1: Check if credentials path is configured
            if not settings.FIREBASE_CREDENTIALS_PATH:
                self._is_initialized = False
                self._status_message = (
                    "Firebase is not configured: neither FIREBASE_CREDENTIALS_JSON nor "
                    "FIREBASE_CREDENTIALS_PATH is set."
                )
                logger.warning(self._status_message)
                return False

            # Step 2: Check if credentials file actually exists
            if cred_path is None or not cred_path.is_file():
                self._is_initialized = False
                self._status_message = (
                    f"Firebase credentials file not found at: '{settings.FIREBASE_CREDENTIALS_PATH}'. "
                    "Please place your serviceAccountKey.json file in the configured path."
                )
                logger.warning(self._status_message)
                return False

            logger.info("Attempting Firebase Admin SDK initialization from %s", cred_path)
            cred = credentials.Certificate(str(cred_path))

        # Step 3: Attempt initialization with resolved credentials
        try:
            # Use project ID if specified, or let the certificate provide it
            options: Dict[str, Any] = {}
            if settings.FIREBASE_PROJECT_ID:
                options["projectId"] = settings.FIREBASE_PROJECT_ID

            # Initialize Firebase App (singleton-safe)
            if not firebase_admin._apps:
                self._app = firebase_admin.initialize_app(cred, options=options or None)
            else:
                self._app = firebase_admin.get_app()

            # Initialize Firestore Client
            self._db = firestore.client(app=self._app)
            self._is_initialized = True
            self._project_id = (
                settings.FIREBASE_PROJECT_ID
                or (self._app.project_id if hasattr(self._app, "project_id") else "Configured")
            )
            self._status_message = f"Firebase Firestore successfully connected (Project: {self._project_id})"
            logger.info(self._status_message)
            return True

        except Exception as exc:
            self._is_initialized = False
            self._db = None
            self._status_message = f"Firebase initialization failed ({type(exc).__name__})."
            logger.error(self._status_message)
            return False

    def get_db(self) -> firestore.Client:
        """
        Retrieves the Firestore client instance.
        Raises RuntimeError if accessed before successful configuration.
        """
        if not self._is_initialized or self._db is None:
            raise RuntimeError(
                f"Cannot access Cloud Firestore: {self._status_message}. "
                "Configure valid credentials in backend/.env to enable database operations."
            )
        return self._db

    def get_status_info(self) -> Dict[str, Any]:
        """Provides an honest status report for system health checks."""
        return {
            "configured": self._is_initialized,
            "project_id": self._project_id if self._is_initialized else None,
            "message": self._status_message,
            "credentials_json_provided": bool(
                (getattr(settings, "FIREBASE_CREDENTIALS_JSON", None) or "").strip()
            ),
            "credentials_path_provided": bool(settings.FIREBASE_CREDENTIALS_PATH),
        }


# Singleton manager instance
firebase_manager = FirebaseManager()
