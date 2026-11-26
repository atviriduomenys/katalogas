from django.core.management.base import BaseCommand

from vitrina.structure import spinta as spinta_adapter
from vitrina.structure.manifest_build import build_manifest
from vitrina.structure.models import MANIFEST_ACTIVE_STATES, Manifest


class Command(BaseCommand):
    help = "Build again the Manifests whose spinta_version differs from the running Spinta, from the rows (spec 6.5)."

    def add_arguments(self, parser):
        parser.add_argument("version_id", nargs="?", type=int, help="Only this version id.")

    def handle(self, *args, version_id=None, **options):
        running = spinta_adapter.version()
        manifests = Manifest.objects.select_related("version").exclude(spinta_version=running)
        if version_id is not None:
            manifests = manifests.filter(version_id=version_id)

        rebuilt = skipped = 0
        for manifest in manifests.order_by("version_id"):
            if manifest.state in MANIFEST_ACTIVE_STATES:
                skipped += 1
                self.stderr.write(f"Skipped version {manifest.version_id}: a job is running.")
                continue
            build_manifest(manifest.version)
            rebuilt += 1
        self.stdout.write(f"Rebuilt {rebuilt} manifest(s), skipped {skipped}. Spinta {running}.")
