"""Read-only Dreamship v1 connection diagnostic; no production actions."""
from django.core.management.base import BaseCommand, CommandError
from routing.connection_center import check_dreamship
from routing.provider_api import ProviderProbeError

class Command(BaseCommand):
    help = "GET Dreamship shops (limit=1), không gửi đơn hoặc hiển thị dữ liệu khách."
    def handle(self, *args, **kwargs):
        try:
            result = check_dreamship()
        except ProviderProbeError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS("DREAMSHIP: READ ENDPOINT OK"))
        self.stdout.write(result["metadata"])
        self.stdout.write("Không gửi đơn, không ghi DB, không in API key.")
