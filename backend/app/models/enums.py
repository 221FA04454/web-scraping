"""Domain enumerations for database models and API schemas."""

from enum import StrEnum


class SourceType(StrEnum):
    """Origin type of an ingestion source."""

    URL = "url"
    UPLOAD = "upload"
    CRAWL_SEED = "crawl_seed"


class DocumentStatus(StrEnum):
    """Lifecycle status of a logical document."""

    ACTIVE = "active"
    ARCHIVED = "archived"
    DELETED = "deleted"


class JobType(StrEnum):
    """Type of asynchronous processing job."""

    DISCOVER_SOURCE = "discover_source"
    COLLECT_TOPIC = "collect_topic"
    ANALYZE_DOCUMENT = "analyze_document"
    PUBLISH_TOPIC_PDF = "publish_topic_pdf"
    CREATE_ZIP_ARCHIVE = "create_zip_archive"
    INGEST_URL = "ingest_url"
    INGEST_FILE = "ingest_file"
    EXTRACT = "extract"
    CLASSIFY = "classify"
    GENERATE_PDF = "generate_pdf"
    BULK_AGGREGATE = "bulk_aggregate"


class JobStatus(StrEnum):
    """Execution status of a processing job."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobStage(StrEnum):
    """Current pipeline stage of a processing job."""

    PENDING = "pending"
    FETCHING = "fetching"
    PRESERVING = "preserving"
    EXTRACTING = "extracting"
    CLASSIFYING = "classifying"
    GENERATING_PDF = "generating_pdf"
    FINALIZING = "finalizing"


class JobOutcome(StrEnum):
    """Terminal or intermediate outcome of a processing job."""

    SUCCEEDED = "succeeded"
    PARTIAL_SUCCESS = "partial_success"
    SKIPPED_DUPLICATE = "skipped_duplicate"
    FAILED_RETRYABLE = "failed_retryable"
    FAILED_PERMANENT = "failed_permanent"
    BLOCKED_ROBOTS = "blocked_robots"
    CANCELLED = "cancelled"


class ClassificationSource(StrEnum):
    """How a document classification was produced."""

    AUTO = "auto"
    MANUAL = "manual"
    HYBRID = "hybrid"


class ReviewStatus(StrEnum):
    """Human review decision for a document version."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CHANGES_REQUESTED = "changes_requested"


class ArtifactType(StrEnum):
    """Type of generated PDF artifact."""

    SINGLE_PDF = "single_pdf"
    AGGREGATE_PDF = "aggregate_pdf"
    TOPIC_SUBTOPIC_PDF = "topic_subtopic_pdf"
    TOPIC_MASTER_PDF = "topic_master_pdf"


class SapProductCategory(StrEnum):
    """Supported SAP product documentation categories."""

    S4HANA = "s4hana"
    BRIM = "brim"
    ECC = "ecc"
    ABAP = "abap"
    FIORI = "fiori"
    BTP = "btp"
    BASIS = "basis"
    HANA = "hana"
    BW4HANA = "bw4hana"
    PI_PO = "pi_po"
    INTEGRATION_SUITE = "integration_suite"
    SUCCESSFACTORS = "successfactors"
    ARIBA = "ariba"
    ANALYTICS_CLOUD = "analytics_cloud"
    DATASPHERE = "datasphere"
    SECURITY = "security"
    CLOUD_ALM = "cloud_alm"
    SOLUTION_MANAGER = "solution_manager"
    OTHER = "other"


class DiscoveredUrlStatus(StrEnum):
    """Lifecycle status of a discovered documentation URL."""

    PENDING = "pending"
    QUEUED = "queued"
    INGESTED = "ingested"
    SKIPPED_DUPLICATE = "skipped_duplicate"
    FAILED = "failed"
    BLOCKED_ROBOTS = "blocked_robots"


class ExtractionStatus(StrEnum):
    """Content extraction status for a document."""

    PENDING = "pending"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"


class AcquisitionMethod(StrEnum):
    """How documentation is acquired from a registered source."""

    WEB_CRAWL = "web_crawl"
    APPROVED_API = "approved_api"
    OFFICIAL_DOWNLOAD = "official_download"
    USER_UPLOAD = "user_upload"


class SourceAccessStatus(StrEnum):
    """Verified access and robots policy status for a registered source."""

    ACCESSIBLE = "accessible"
    RESTRICTED_ROBOTS = "restricted_robots"
    AUTH_REQUIRED = "auth_required"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"

