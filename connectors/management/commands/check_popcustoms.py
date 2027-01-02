from django.core.management.base import BaseCommand, CommandError

from connectors.models import ChannelAccount
from connectors.popcustoms import PopCustomsConnector, PopCustomsError


class Command(BaseCommand):
    help = 'Check the PopCustoms key and order address by sending an order for a SKU that does not exist.'

    def handle(self, *args, **options):
        channel = ChannelAccount.objects.filter(provider=ChannelAccount.Provider.POPCUSTOMS, is_active=True).first()
        if not channel:
            raise CommandError('No active PopCustoms channel.')
        try:
            ok, message = PopCustomsConnector(channel).check_connection()
        except (PopCustomsError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        if not ok:
            raise CommandError(message)
        self.stdout.write(message)
