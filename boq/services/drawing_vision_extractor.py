"""Extract visible measurement evidence from drawing PDFs with Groq vision."""

import base64
import json
import logging

import fitz
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage

from boq.models import DrawingEvidence
from qs_ai_project.ai_provider import get_ai_client_and_model

logger = logging.getLogger(__name__)


class DrawingVisionExtractor:
    """Render drawing sheets into overlapping regions and read visible data.

    This extracts source evidence, not measured BoQ quantities. The BoQ AI
    receives the extracted dimension strings, schedules, specifications, and
    page references and performs the take-off from that evidence.
    """

    DPI = 200
    OVERLAP = 0.08
    REGIONS_PER_REQUEST = 3  # Groq vision accepts up to three images per request.

    SYSTEM_PROMPT = """You are reading a construction drawing for a quantity surveyor.
Extract only information visibly printed or drawn in the supplied image regions.
Do not calculate quantities, infer dimensions from scale, assume typical sizes,
complete cut-off text, or invent specifications. Preserve dimension strings,
units, grid/room/member references, schedule marks, and specification labels
exactly as legible. For a mark that is unclear, report the ambiguity in
clarifications and do not present a guessed reading as fact. Ignore title-block
administrative details except drawing number, title, revision, and stated scale.

Return only JSON in this shape:
{"regions":[{"region":"the supplied region label","drawing_metadata":{"number":"","title":"","revision":"","scale":""},
 "dimensions":[{"text":"dimension exactly as printed","context":"what it measures or nearby reference","confidence":0.0}],
 "schedule_entries":[{"reference":"","description":"visible schedule text","dimensions":"visible sizes","confidence":0.0}],
 "specifications":[{"text":"visible material, grade, level, or construction note","context":"where it applies","confidence":0.0}],
 "clarifications":["specific illegible, cut-off, or ambiguous information"]}]}
Use empty strings and arrays when information is not present. Confidence is 0 to 1.
"""

    @classmethod
    def _render_regions(cls, page):
        width = float(page.rect.width)
        height = float(page.rect.height)
        mid_x = width / 2
        mid_y = height / 2
        overlap_x = width * cls.OVERLAP
        overlap_y = height * cls.OVERLAP
        regions = (
            ("upper-left", fitz.Rect(0, 0, mid_x + overlap_x, mid_y + overlap_y)),
            ("upper-right", fitz.Rect(mid_x - overlap_x, 0, width, mid_y + overlap_y)),
            ("lower-left", fitz.Rect(0, mid_y - overlap_y, mid_x + overlap_x, height)),
            ("lower-right", fitz.Rect(mid_x - overlap_x, mid_y - overlap_y, width, height)),
        )
        matrix = fitz.Matrix(cls.DPI / 72, cls.DPI / 72)
        for label, clip in regions:
            pixmap = page.get_pixmap(matrix=matrix, clip=clip, alpha=False)
            yield label, pixmap.tobytes("png")

    @classmethod
    def _extract_regions(cls, client, model, image_regions, *, filename, page_number):
        content = [
            {
                "type": "text",
                "text": (
                    f"Drawing file: {filename}. Page: {page_number}. "
                    "The following images show labeled, overlapping regions "
                    "of this page. Return one result for each provided label. "
                    "The application supplies the page and region references."
                ),
            }
        ]
        expected_regions = []
        for label, png_bytes in image_regions:
            expected_regions.append(label)
            image_data_url = (
                "data:image/png;base64,"
                + base64.b64encode(png_bytes).decode("ascii")
            )
            content.extend(
                [
                    {"type": "text", "text": f"Next image region label: {label}"},
                    {
                        "type": "image_url",
                        "image_url": {"url": image_data_url, "detail": "high"},
                    },
                ]
            )

        try:
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": cls.SYSTEM_PROMPT},
                    {"role": "user", "content": content},
                ],
                response_format={"type": "json_object"},
                max_completion_tokens=6000,
                temperature=0,
            )
        except Exception:
            logger.exception(
                "Groq vision request failed for %s page %d",
                filename,
                page_number,
            )
            raise

        try:
            data = json.loads(response.choices[0].message.content or "")
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError(
                f"Groq returned invalid visual extraction JSON for {filename}, "
                f"page {page_number}: {exc}"
            ) from exc

        extracted_regions = data.get("regions") if isinstance(data, dict) else None
        if not isinstance(extracted_regions, list):
            raise ValueError(
                f"Groq visual extraction for {filename}, page {page_number} "
                "must contain a regions list."
            )
        by_label = {
            item.get("region"): item
            for item in extracted_regions
            if isinstance(item, dict) and isinstance(item.get("region"), str)
        }
        missing_regions = [label for label in expected_regions if label not in by_label]
        if missing_regions:
            raise ValueError(
                f"Groq omitted region(s) {', '.join(missing_regions)} for "
                f"{filename}, page {page_number}."
            )

        for label in expected_regions:
            item = by_label[label]
            for field in ("dimensions", "schedule_entries", "specifications", "clarifications"):
                if field not in item:
                    item[field] = []
                elif not isinstance(item[field], list):
                    raise ValueError(
                        f"Groq returned an invalid {field} list for {filename}, "
                        f"page {page_number}, region {label}."
                    )
        return [by_label[label] for label in expected_regions]

    @classmethod
    def extract_document(cls, document):
        """Return visible evidence for each page of one drawing PDF."""
        client, model = get_ai_client_and_model(provider_override="groq", vision=True)
        if client is None:
            raise RuntimeError(
                "GROQ_API_KEY is not configured. Visual drawing extraction "
                "requires Groq vision and will not substitute OCR or guessed data."
            )

        max_pages = int(getattr(settings, "BOQ_VISION_MAX_PAGES", 80))
        output = [
            f"Visual drawing evidence from {document.original_filename}. "
            "Values below are AI readings of visible source information; use "
            "only clear dimensions and preserve the stated page references."
        ]
        with document.file.open("rb") as source:
            pdf_bytes = source.read()

        try:
            pdf = fitz.open(stream=pdf_bytes, filetype="pdf")
        except Exception as exc:
            raise ValueError(
                f"Could not open drawing PDF {document.original_filename}: {exc}"
            ) from exc

        try:
            if len(pdf) > max_pages:
                raise ValueError(
                    f"Drawing PDF {document.original_filename} has {len(pdf)} pages; "
                    f"the Groq vision limit is {max_pages}. Increase "
                    "BOQ_VISION_MAX_PAGES to process this drawing set."
                )

            for page_number, page in enumerate(pdf, start=1):
                regions = list(cls._render_regions(page))
                for start in range(0, len(regions), cls.REGIONS_PER_REQUEST):
                    batch = regions[start : start + cls.REGIONS_PER_REQUEST]
                    extracted = cls._extract_regions(
                        client,
                        model,
                        batch,
                        filename=document.original_filename,
                        page_number=page_number,
                    )
                    for region_data in extracted:
                        region = region_data["region"]
                        image_bytes = dict(regions)[region]
                        evidence = DrawingEvidence.objects.filter(
                            document=document,
                            page_number=page_number,
                            region=region,
                        ).first()
                        if evidence is None:
                            evidence = DrawingEvidence(
                                document=document,
                                page_number=page_number,
                                region=region,
                                organization=document.organization,
                            )
                        elif evidence.image and default_storage.exists(evidence.image.name):
                            default_storage.delete(evidence.image.name)

                        evidence.extracted_data = region_data
                        evidence.ai_model = model
                        evidence.image.save(
                            f"page-{page_number:04d}-{region}.png",
                            ContentFile(image_bytes),
                            save=False,
                        )
                        evidence.save()
                        region_data["source_evidence_id"] = str(evidence.id)
                        output.append(
                            json.dumps(
                                {
                                    "source": document.original_filename,
                                    "page": page_number,
                                    **region_data,
                                },
                                ensure_ascii=False,
                            )
                        )
        finally:
            pdf.close()

        return "\n".join(output)

    @classmethod
    def extract_documents(cls, documents):
        evidence = []
        for document in documents:
            if document.document_type == "drawing":
                evidence.append(cls.extract_document(document))
        return "\n\n".join(evidence)
