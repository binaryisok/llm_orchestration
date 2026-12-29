from fastapi import APIRouter, Request, Response

from app.gateway import Gateway
from app.ledger import MinuteUsage

router = APIRouter()


@router.get("/internal/v1/usage")
def usage(request: Request, response: Response) -> MinuteUsage:
    """Signed account's current minute totals and limits, including pending
    token reservations. resets_at is the next minute boundary in Unix seconds.
    Reading usage consumes no model budget.
    """
    response.headers["Cache-Control"] = "no-store"
    gateway: Gateway = request.app.state.gateway
    return gateway.usage(str(request.state.owner))
