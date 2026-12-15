from django.core.management.base import BaseCommand
from django.db import transaction

from atg.services.evidence_refresh import lock_stores
from tankgauge.logic.capacity_resolution import CapacityResolutionService
from tankgauge.models import StoreTankMapping, TankCapacityProfileHistory


class Command(BaseCommand):
    help = "Preview or apply provisional capacity profiles from Veeder evidence."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--store", type=int)

    def handle(self, *args, **options):
        mappings = StoreTankMapping.objects.select_related("store").order_by(
            "store__store_num", "tank_index", "id"
        )
        if options.get("store") is not None:
            mappings = mappings.filter(store__store_num=options["store"])

        changed = skipped = unresolved = 0
        resolver = CapacityResolutionService()
        for mapping in mappings:
            if mapping.physical_capacity_gallons is not None:
                skipped += 1
                continue

            selected = resolver.mapping_observations(mapping)
            resolution = resolver.resolve_observations(selected, mapping)
            if not resolution.usable:
                unresolved += 1
                self.stdout.write(
                    f"UNRESOLVED store={mapping.store.store_num} tank={mapping.tank_index}"
                )
                continue

            reading = selected.latest
            baseline = resolution.physical_capacity_gallons
            changed += 1
            self.stdout.write(
                f"{'APPLY' if options['apply'] else 'PREVIEW'} "
                f"store={mapping.store.store_num} tank={mapping.tank_index} "
                f"capacity={baseline} endpoint={reading.ullage_endpoint_gallons} "
                f"printed_capacity={reading.printed_physical_capacity_gallons} "
                f"source={resolution.authority}"
            )
            if options["apply"]:
                with transaction.atomic():
                    lock_stores([mapping.store_id])
                    locked = StoreTankMapping.objects.select_for_update().get(pk=mapping.pk)
                    current = resolver.resolve_observations(resolver.mapping_observations(locked), locked)
                    if locked.profile_version != mapping.profile_version or locked.physical_capacity_gallons is not None or current != resolution:
                        changed -= 1
                        skipped += 1
                        continue
                    mapping = locked
                    previous_basis = mapping.ullage_endpoint_percent_exact
                    mapping.profile_version += 1
                    mapping.physical_capacity_gallons = baseline
                    mapping.capacity_source = resolution.authority
                    mapping.profile_status = "LEGACY_UNVERIFIED"
                    mapping.capacity_verified = False
                    mapping.ullage_endpoint_percent_exact = resolution.ullage_endpoint_percent_exact
                    mapping.save(
                        update_fields=[
                            "physical_capacity_gallons",
                            "capacity_source",
                            "profile_status",
                            "capacity_verified",
                            "ullage_endpoint_percent_exact",
                            "profile_version",
                            "capacity_updated_at",
                        ]
                    )
                    TankCapacityProfileHistory.objects.create(
                        mapping=mapping,
                        profile_version=mapping.profile_version,
                        previous_capacity_gallons=None,
                        new_capacity_gallons=baseline,
                        new_verified=False,
                        new_source="LEGACY_ASSUMED",
                        previous_basis_percent=previous_basis,
                        new_basis_percent=mapping.ullage_endpoint_percent_exact,
                        reason="Provisional Veeder capacity backfill",
                        actor_type="COMMAND",
                        source_evidence_ids=[str(reading.id)],
                    )

        mode = "APPLIED" if options["apply"] else "PREVIEW"
        self.stdout.write(
            self.style.SUCCESS(
                f"{mode}: changed={changed} skipped={skipped} unresolved={unresolved}"
            )
        )
