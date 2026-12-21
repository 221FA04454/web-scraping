"""Application domain and infrastructure exception hierarchy."""


class AppError(Exception):
    """Base exception for all application errors."""

    def __init__(self, message: str, *, code: str = "APP_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class ConfigurationError(AppError):
    """Raised when required configuration is invalid or missing."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="CONFIGURATION_ERROR")


class StorageError(AppError):
    """Raised on storage backend failures."""

    def __init__(self, message: str, *, code: str = "STORAGE_ERROR") -> None:
        super().__init__(message, code=code)


class StorageNotFoundError(StorageError):
    """Raised when a requested object key does not exist in storage."""

    def __init__(self, key: str) -> None:
        super().__init__(f"Storage object not found: {key}", code="STORAGE_NOT_FOUND")
        self.key = key


class InvalidStorageKeyError(StorageError):
    """Raised when a storage key is malformed or attempts path traversal."""

    def __init__(self, key: str) -> None:
        super().__init__(f"Invalid storage key: {key}", code="INVALID_STORAGE_KEY")
        self.key = key

