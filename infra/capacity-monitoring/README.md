# Capacity alarms (draft)

Seven alarms on metrics the web process publishes in `FitX/Runtime`. Nothing
applies this stack; it needs a founder decision after the capacity release.

| Alarm | Fires when | Metric |
|---|---|---|
| Sign-In-Refused | 1 sign-up, code check or sign-in refused in 5 min | `JourneySteps` |
| AI-Refused | more than 5 plan or Coach requests refused in 10 min | `JourneySteps` |
| AI-Day-60-Percent / AI-Day-80-Percent | share of the shared daily AI calls used | `AiLimitUsedPercent` |
| AI-Places-Full | all AI places in use in each of 5 minutes | `PlacesPeak` |
| Threads-Full | all threads busy in each of 5 minutes | `RequestsPeak` |
| Database-Wait | 1 request got no database connection within the pool wait | `DbPoolTimeouts` |

- `refused` counts 429 and 503. That includes a person's own limit, so
  AI-Refused can fire without a server problem: read `AiSpendGuardRejections`
  and `GateRejections` next to it for the reason.
- `...Peak` metrics are the highest value since the last flush, not a sample at
  one instant.
- The day-limit alarms keep their state when there is no AI traffic, so they go
  back to OK with the first AI call after 00:00 UTC.
- `AiPlaces` and `WebThreads` must follow the running release.
- Cost, estimated from list prices: alarms $0.10 each (the two with three
  metrics $0.30 each) = $1.10 a month; metrics $0.30 per series that occurs.
- Rollback: delete the stack. `RUNTIME_METRICS_ENABLED=0` stops publishing.
