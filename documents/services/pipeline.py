# documents/services/pipeline.py

from documents.enums import DocumentStatus
from documents.services.pdf_extractor import PDFExtractorService

from audit.services import AuditService


class DocumentProcessingPipeline:

    def __init__(self, document):
        self.document = document

    def process(self):

        try:
            text = PDFExtractorService.extract_text(
                self.document.file
            )
        except Exception as exc:
            self.document.status = DocumentStatus.FAILED
            self.document.processing_error = str(exc)
            self.document.save(
                update_fields=["status", "processing_error", "updated_at"]
            )
            AuditService.document(
                "extraction_failed",
                document=self.document,
                message=str(exc),
            )
            raise

        if not text or not text.strip():
            msg = "No readable text could be extracted from the uploaded PDF."
            self.document.status = DocumentStatus.FAILED
            self.document.processing_error = msg
            self.document.save(
                update_fields=["status", "processing_error", "updated_at"]
            )
            AuditService.document(
                "extraction_failed",
                document=self.document,
                message=msg,
            )
            raise ValueError(msg)

        AuditService.document(
            "extracted",
            document=self.document,
            message=f"Extracted {len(text)} characters from PDF.",
        )

        self.document.extracted_text = text
        self.document.status = DocumentStatus.STRUCTURING
        self.document.save(
            update_fields=["extracted_text", "status", "updated_at"]
        )

        self.document.status = DocumentStatus.PROCESSED
        self.document.processing_error = ""
        self.document.save(
            update_fields=["status", "processing_error", "updated_at"]
        )

        return None