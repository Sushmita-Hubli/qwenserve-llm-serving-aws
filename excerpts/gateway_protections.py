"""Excerpt from services/gateway/main.py (my additions to the course base).
RateLimiter and NoopRateLimiter are the course starter hooks. TokenBucketRateLimiter
and AdmissionController are mine.
Token-bucket rate limiter (cost = max_tokens, unused tokens refunded) and the
admission controller (fast 429 when every inference slot is taken).
"""
import asyncio
import time
from typing import List, Optional

class RateLimiter:
    async def check(self, req: "ChatRequest") -> Optional[JSONResponse]:
        """Return None to allow the request, or a response to send instead."""
        raise NotImplementedError

    def refund(self, user_id: str, tokens: float) -> None:
        """Give back tokens that were charged but not used. Default: nothing."""
        return None


class NoopRateLimiter(RateLimiter):
    async def check(self, req):
        return None


class TokenBucketRateLimiter(RateLimiter):
    """Per-user token bucket. The cost of a request is its max_tokens, because
    output tokens are what actually use the model's slots, not request count.
    A user asking for 256 tokens pays more than one asking for 20. When the
    answer is shorter than max_tokens, the difference is refunded, so in the
    long run users pay for the tokens they really generated.

    State is in memory: correct for one gateway task. With several gateway
    tasks each would keep its own buckets (limits would multiply); the fix is
    a shared store such as Redis (see W10 rate-limiting notes)."""

    def __init__(self, burst: float, refill_per_s: float):
        self.burst = burst
        self.refill = refill_per_s
        self.buckets = {}  # user_id -> [tokens, last_ts]

    async def check(self, req):
        now = time.monotonic()
        cost = float(req.max_tokens)
        bucket = self.buckets.setdefault(req.user_id, [self.burst, now])
        tokens = min(self.burst, bucket[0] + (now - bucket[1]) * self.refill)
        bucket[1] = now
        if tokens >= cost:
            bucket[0] = tokens - cost
            return None
        bucket[0] = tokens
        wait_s = max(1, int((cost - tokens) / self.refill) + 1)
        emit_metrics(RateLimited=1)
        log(event="rate_limited", user_id=req.user_id, cost=cost, wait_s=wait_s)
        return JSONResponse(
            {"error": "rate_limited", "detail": "token budget exceeded", "retry_after_s": wait_s},
            status_code=429,
            headers={"Retry-After": str(wait_s)},
        )

    def refund(self, user_id, tokens):
        bucket = self.buckets.get(user_id)
        if bucket is not None and tokens > 0:
            bucket[0] = min(self.burst, bucket[0] + tokens)


class AdmissionTicket:
    """One in-flight request. release() is idempotent: the response generator
    and a background task may both call it, and it still counts only once."""

    def __init__(self, controller: "AdmissionController"):
        self._controller = controller
        self._released = False

    def release(self):
        if not self._released:
            self._released = True
            self._controller.inflight = max(0, self._controller.inflight - 1)


class AdmissionController:
    """Fail fast instead of failing slow. Counts requests in flight in THIS
    gateway. If the model has no free slot, queueing only makes the client wait
    until the load balancer cuts the connection (504 after 60 s). A quick 429
    with Retry-After is cheaper for everyone."""

    def __init__(self, max_inflight: int, retry_after_s: int):
        self.max_inflight = max_inflight
        self.retry_after_s = retry_after_s
        self.inflight = 0

    def try_acquire(self) -> Optional[AdmissionTicket]:
        if self.inflight >= self.max_inflight:
            return None
        self.inflight += 1
        return AdmissionTicket(self)


# ----------------------------------------------------------------------------
# Repository: conversation store (Week 2 / Week 6 repository pattern)
