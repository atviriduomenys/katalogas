import contextlib
import io

from celery import shared_task
from .models import ManifestValidationEntry, ValidationStatus, UMLDiagram, UMLDiagramStatus
from spinta.core.context import create_context
from spinta.cli.config import check
from spinta.core.enums import Mode
from types import SimpleNamespace
from uuid import UUID
from vitrina.structure.services import generate_mermaid_diagram
from vitrina.structure.manifest_build import run_manifest_job
from vitrina.structure.imports import run_structure_import


@shared_task
def validate_manifest_task(manifest_id: UUID) -> None:
    manifest = ManifestValidationEntry.objects.get(pk=manifest_id)
    ctx = SimpleNamespace(obj=create_context("cli"))

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            check(ctx, manifests=[str(manifest.manifest_file.path)], mode=Mode("internal"))
            manifest.validation_status = ValidationStatus.VALID
            manifest.error_message = ""
        except Exception as e:
            manifest.validation_status = ValidationStatus.INVALID
            manifest.error_message = f"Exception: {e}"

    logs = buf.getvalue()
    if "Context:" in logs or "Total errors" in logs:
        manifest.validation_status = ValidationStatus.INVALID
        manifest.error_message = logs

    manifest.save(update_fields=["validation_status", "error_message", "updated_at"])


@shared_task
def update_uml_diagram(uml_id: UUID) -> None:
    uml_diagram = UMLDiagram.objects.prefetch_related("metadata_version__dataset").get(pk=uml_id)
    current_version = uml_diagram.version_counter
    try:
        mermaid = generate_mermaid_diagram(uml_diagram.metadata_version.dataset, uml_diagram.metadata_version)
    except Exception as e:
        uml_diagram.refresh_from_db()
        uml_diagram.status = (
            UMLDiagramStatus.FAILED if uml_diagram.version_counter == current_version else UMLDiagramStatus.OUTDATED
        )
        uml_diagram.error_message = str(e) if uml_diagram.version_counter == current_version else None
        uml_diagram.save(update_fields=["status", "error_message", "updated_at"])
        return

    uml_diagram.refresh_from_db()
    if uml_diagram.version_counter == current_version:
        uml_diagram.mermaid = mermaid
        uml_diagram.status = UMLDiagramStatus.UP_TO_DATE
    else:
        uml_diagram.status = UMLDiagramStatus.OUTDATED
    uml_diagram.error_message = None
    uml_diagram.save(update_fields=["mermaid", "status", "error_message", "updated_at"])


@shared_task(bind=True)
def build_manifest_task(self, version_id: int) -> None:
    """Post-processing job of a draft (spec 6.5). Its id is the Manifest `task_id`, which a newer job replaces."""
    run_manifest_job(version_id, self.request.id)


@shared_task(bind=True)
def run_structure_import_task(self, import_id: int) -> None:
    """The import job of an uploaded structure file (spec 6.6). Its id is the record's `task_id`."""
    run_structure_import(import_id, self.request.id)
