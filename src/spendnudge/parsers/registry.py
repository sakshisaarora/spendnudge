from spendnudge.domain.models import ParsedSms
from spendnudge.parsers.banks import generic, hdfc, icici
from spendnudge.parsers.base import Parser

# Order matters: specific bank formats first, the generic fallback last.
PARSERS: tuple[Parser, ...] = (icici.parse, hdfc.parse, generic.parse)


def parse_sms(redacted_text: str) -> ParsedSms | None:
    normalized = " ".join(redacted_text.split())
    for parser in PARSERS:
        if parsed := parser(normalized):
            return parsed
    return None
