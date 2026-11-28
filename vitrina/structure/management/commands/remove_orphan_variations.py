from django.core.management.base import BaseCommand

from vitrina.structure.services import remove_orphan_variations


class Command(BaseCommand):
    help = "Delete element variations that no version holds (spec 6.3)."

    def handle(self, *args, **options):
        for label, count in remove_orphan_variations().items():
            self.stdout.write(f"{label}: removed {count}.")
