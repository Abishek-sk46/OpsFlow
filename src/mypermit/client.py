from typing import Optional

from django.conf import settings
from permit import Permit

_permit_client: Optional[Permit] = None


def get_permit_client() -> Permit:
    global _permit_client
    if _permit_client is not None:
        return _permit_client

    pdp_url = settings.PERMIT_PDP_ENDPOINT
    api_key = settings.PERMIT_API_KEY
    if not api_key:
        raise ValueError("PERMIT_API_KEY was not set in django settings.")

    _permit_client = Permit(
        pdp=pdp_url,
        token=api_key,
    )
    return _permit_client
