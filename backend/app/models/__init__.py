"""Export all 19 core SQLAlchemy ORM models and domain enums."""

from app.models.artifact import ArtifactDocumentVersion, GeneratedArtifact, PdfTemplate, PublishedArchive
from app.models.classification import (
    ClassificationSapTable,
    ClassificationTransactionCode,
    DocumentClassification,
)
from app.models.enums import (
    AcquisitionMethod,
    ArtifactType,
    ClassificationSource,
    DiscoveredUrlStatus,
    DocumentStatus,
    ExtractionStatus,
    JobOutcome,
    JobStage,
    JobStatus,
    JobType,
    ReviewStatus,
    SapProductCategory,
    SourceAccessStatus,
    SourceType,
)
from app.models.extraction import ExtractedContent, ExtractedImage, ExtractedSection
from app.models.ingestion import (
    DiscoveredUrl,
    Document,
    DocumentTopic,
    DocumentVersion,
    Source,
    SourceRelease,
    SourceTopic,
)
from app.models.processing import ProcessingHistory, ProcessingJob
from app.models.review import ReviewRecord
from app.models.sap_taxonomy import (
    SapModule,
    SapProduct,
    SapRelease,
    SapTable,
    SapTopic,
    SapTransactionCode,
)

__all__ = [
    # Enums
    "AcquisitionMethod",
    "ArtifactType",
    "ClassificationSource",
    "DiscoveredUrlStatus",
    "DocumentStatus",
    "ExtractionStatus",
    "JobOutcome",
    "JobStage",
    "JobStatus",
    "JobType",
    "ReviewStatus",
    "SapProductCategory",
    "SourceAccessStatus",
    "SourceType",
    # Core Tables
    "Source",
    "SourceRelease",
    "SourceTopic",
    "DiscoveredUrl",
    "Document",
    "DocumentTopic",
    "DocumentVersion",
    "ProcessingJob",
    "ProcessingHistory",
    "ExtractedContent",
    "ExtractedSection",
    "ExtractedImage",
    "SapProduct",
    "SapRelease",
    "SapModule",
    "SapTopic",
    "SapTransactionCode",
    "SapTable",
    "DocumentClassification",
    "ClassificationTransactionCode",
    "ClassificationSapTable",
    "ReviewRecord",
    "GeneratedArtifact",
    "ArtifactDocumentVersion",
    "PdfTemplate",
    "PublishedArchive",
]

