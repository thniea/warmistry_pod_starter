"""One safe pilot QA report: no remote HTTP and no customer PII."""
from django.core.management.base import BaseCommand
from routing.models import PilotDispatchIntent, PilotDispatchReservation
from routing.pilot_control import pilot_status


class Command(BaseCommand):
    help = "Báo cáo 2 slot pilot và những khóa chống gửi trùng (offline)."

    def handle(self, *args, **options):
        intents = list(PilotDispatchIntent.objects.select_related(
            "line__order", "requested_by", "reviewed_by"
        ).order_by("slot_number"))
        self.stdout.write("WARMISTRY PILOT CHECK — NO NETWORK / LIVE SEND DISABLED")
        self.stdout.write(f"Lifetime slots allocated: {len(intents)}/2")
        for intent in intents:
            status = pilot_status(intent.line)
            reserved = PilotDispatchReservation.objects.filter(intent=intent).exists()
            self.stdout.write(
                f"Slot {intent.slot_number} | {intent.line.order.order_name} | "
                f"{intent.provider} | {intent.status} | "
                f"FRESH={status['fresh']} | RESERVED_OFFLINE={reserved}"
            )
        self.stdout.write("CREATE / CANCEL / SHOPIFY WRITES: DISABLED")
