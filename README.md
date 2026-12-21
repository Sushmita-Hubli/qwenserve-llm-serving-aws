# QwenServe: serving an LLM on AWS without letting it fall over

I deployed a quantized **Qwen3.5-2B** model (Q4_K_M) with **llama.cpp** on **AWS ECS Fargate** behind a **FastAPI gateway**, then turned a service that collapsed under load into one that turns excess traffic away in under 0.35 s.

This was my INFO 7375 capstone at Northeastern University (Dec 2026).

| | Without the gateway | With the gateway |
|---|---|---|
| 30 requests in 60 s (collapse test) | 4 served, **26 timeouts (HTTP 504)** | 8 served, **22 fast 429s**, 0 timeouts |
| Time to reject | about 60 s, then a 504 | 37 to 344 ms (mean 75 ms) |
| 12 requests over 240 s (normal load) | all served | all served (mean 14.7 s, p95 15.2 s) |

## Architecture

```mermaid
flowchart LR
  C[Client<br/>Artillery, curl] --> PA[Public ALB<br/>port 80]
  PA --> G["Gateway (Fargate, 0.5 vCPU)<br/>FastAPI<br/>admission control, token bucket,<br/>safety filter, conversation store"]
  G --> IA[Internal ALB<br/>port 8080]
  IA --> I["Inference (Fargate, 4 vCPU, 8 GB)<br/>llama-server, Qwen3.5-2B Q4_K_M<br/>4 slots"]
  G --> D[(DynamoDB<br/>conversations, 7-day TTL)]
  S3[(S3 model bucket<br/>outside the stack)] -.copied at startup.-> I
  G -.metrics.-> CW[CloudWatch dashboard]
  I -.metrics.-> CW
```

Everything is defined in **AWS CDK (Python)**. The stack costs about $0.35 per hour while it exists, so I deployed it only for testing and the presentation, then destroyed it.

## What I built, and what came from the class

The base stack came from the course (W12L1): the VPC, the public and internal load balancers, the Fargate services, the model download from S3, the CloudWatch dashboard and the starter gateway hooks. I added:

1. **Admission control.** At most 4 requests in flight (one per slot), otherwise an immediate HTTP 429 with a `Retry-After` header. The slot is released exactly once, even if a client disconnects mid-stream.
2. **A token-bucket rate limiter.** 1,000-token burst, refilling at 25 tokens per second. A request costs its `max_tokens`, and unused tokens are refunded. A token cap of 256 bounds how long one request can hold a slot.
3. **A DynamoDB conversation store.** The server keeps the history for a `conversation_id` (7-day TTL). It fails open: if the table is unreachable the chat still answers. Client-sent assistant messages are rejected, so users can't rewrite what the model said.
4. **Two new dashboard lines** for 429s from admission control and from the rate limiter.

I also ran the load tests and four break scenarios on the deployed stack and wrote up the results.

## What I measured

- **Throughput.** One request runs at 12.8 tokens/s. Four at once reach only 19.4 tokens/s in total (38% of the ideal 4x), because the slots share 4 vCPU. That gives a capacity of about **0.10 requests/s** (Little's Law).
- **Why 4 slots.** With four requests running, each took about 41 s. A fifth waiting in line would pass the 60 s ALB idle timeout and fail with a 504, so the gateway admits at most four.

## Break scenarios

| Scenario | Result |
|---|---|
| A. Slot exhaustion | **Handled.** 8 OK, 22 fast 429s, 0 timeouts (before: 4 OK, 26 timeouts) |
| B. One long prompt | **Breaks.** A 2,000-token prompt made three short requests wait about 35 s for a first token, while every protection stayed quiet |
| C. ALB idle timeout | **Streaming survives.** Non-streamed: 504 at 15.17 s. Streamed: 200, first token in 179 ms |
| D. Safety filter bypass | **Breaks.** An exact-match filter blocked a direct question, but dashes and a fake assistant turn got the secret out |

B and D are real weaknesses, and the report describes the fixes I would build next: charge for prompt tokens and cap prompt size, take identity from an authenticated token, match output with separators removed, and move the limiter state to Redis.

## What's in this repository

| Path | Contents |
|---|---|
| `docs/` | The full capstone report (PDF) and the presentation slides |
| `excerpts/` | The code I wrote: the rate limiter and admission controller, and the conversation store |

The complete CDK stack, gateway and test scripts are in a private repository, because they build on course material. I'm happy to share access with anyone evaluating my work. Contact: hubli.s@northeastern.edu

## Tech

Python, FastAPI, llama.cpp, AWS CDK, ECS Fargate, Application Load Balancer, VPC, S3, DynamoDB, CloudWatch, Docker, Artillery.

## License

All rights reserved. See `LICENSE`.
