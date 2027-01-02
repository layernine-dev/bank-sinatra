"""List and retrieve Volksbank statements over FinTS in the owner batch or on schedule."""
import os
from pathlib import Path
import sys


DATA_AUTH = None
DOCUMENT_AUTH = None


def main():
    from fints.formals import StatementFormat

    sys.path.insert(0, os.environ.get('BANK_LIB', str(Path(__file__).absolute().parent)))
    import fints_backup as core
    import provider_settings as site
    import fints_sync as job

    pause = job.document_pause('Volksbank')
    os.environ.update(job.login(), FINTS_STATE_FILE=str(job.bank_transactions.STORE / '.fints-client-state'))
    client = core.build_client()
    with job.pause_rejected_login(pause):
        core.bootstrap_client(client)

    def resolve(result):
        if isinstance(result, core.NeedTANResponse):
            if pause:
                # Set before the wait, so that a missed approval is never requested again unattended.
                pause.touch(mode=0o600)
            result = job.wait_for_app(client, result, scheduled=bool(pause))
            site.batch_step('documents')
        return result

    with job.pause_rejected_login(pause), client:
        resolve(client.init_tan_response)
        site.batch_step('documents')
        selected = os.getenv('BANK_STATEMENT_IBANS')
        for account in resolve(client.get_sepa_accounts()):
            if selected is not None and account.iban not in selected.split(','):
                continue
            for entry in resolve(client.get_statements(account)):
                if not entry.collection_possible:
                    continue
                key = f'{entry.date_created} {site.VR_NAME} Kontoauszug xx{account.iban[-4:]} {entry.year}-{entry.statement_number}'
                target = Path(key + '.pdf')
                marker = Path(key + '.stored')
                if marker.exists():
                    continue
                statement = resolve(client.get_statement(account, entry.statement_number, entry.year, StatementFormat.PDF))
                # The marker below prevents another download. Never set it for a partial document.
                if (not statement or not statement.data.startswith(b'%PDF-')
                        or b'%%EOF' not in statement.data[-1024:]):
                    raise ValueError(f'No complete PDF for {key}')
                if statement.account_iban and statement.account_iban != account.iban:
                    raise ValueError(f'Account mismatch for {key}')
                if target.exists() and target.read_bytes() != statement.data:
                    raise ValueError(f'Conflicting file for {key}')
                core.atomic_write(target, statement.data, mode=0o600)
                if target.read_bytes() != statement.data:
                    raise IOError(f'Failed readback for {key}')
                marker.touch()


if __name__ == '__main__':
    main()
