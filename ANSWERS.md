# Answers

## Q1 — MongoDB Schema Design

> Describe the schema/collection structure you chose for storing price data. Why did you design it this way? What trade-offs did you consider (e.g. document size, query patterns, indexing)?

There are 2 collection(prices and pipeline_runs) in our system. Prices is a time series collection because  data grows with every run. Each price document contains ts(price time),pair,price(current format is decimal128),sources.Old price records expire only if PRICE_RETENTION_DAYS is configured. However, Pipeline_runs is a plain collection holding one summary document per pipeline run. pipeline_runs stores the status, results, and issues of each run separately from price history. Its records expire based on a TTL index on started_at(retentition period 7 days). Our data is constantly growing that's why i prefer time series collection. Also,I only store the necessary field for our system.

Trade off: update and delete operations are limited in time-series collection.Also, unique indexes are not supported. Therefore, db cannot prevent duplicate records.

Embedding sources repeat some information in each price document.However, time-series collection can reduce storage cost.

We use distinct in /pairs query, it might be an expensive query(performance constraint) in the future.





## Q2 — Scheduling Approach

> What library or mechanism did you use for scheduling the pipeline (e.g., setInterval, a job queue, something else)? Why did you pick that over the alternatives? What would you change if this needed to run across multiple instances?

I use AsyncIOScheduler(APScheduler library) as repeated job(30 seconds by default) because it works without separate job queue.For example classic cron job does not support 30 second duration. Also, APScheduler handles the missing and overlapping run. However, this suits well within one instance scenario. If we work in multiple instance environment i would run a dedicated scheduler worker.Also, we can use rabbitmq to publish the jobs and separate workers to process them. However, the workers need shared rate limiting and durable idempotency checks to prevent duplicate records.

## Q3 — Data Quality & Edge Cases

> What data quality issues did you anticipate or encounter? How does your code handle them? Give at least two concrete examples.

Decimal precision:Classic binary float can cause a rounding errors. I parse coingecko prices as decimal and use decimal for calculations and store them as decimal128.

Stale prices: sometime exchange may return an old price. If the price is older 300 seconds the pipeline tries the next ranked exchange and records the reason in issues.The api also returns age_seconds and is_stale for store prices.(an XRP price from Coinbase was 864 seconds old and was rejected.)


## Q4 — Testing Strategy

> Describe your testing approach. What did you prioritise testing and why? If you had more time, what additional tests would you add?

If I had more time, I would add data expiration and query performance(with a large price history) test. Also, I would check duplicate runs test with the multiple instance(concurrency safety). I would also run load tests to measure how much traffic we can handle. 


## Q5 — Production Readiness

> If this service were going to production, what would you add or change? Think about: error handling, logging, monitoring, deployment, scaling, security.

First of all api error can be more consistent and alert on repeated pipeline failures, if coingecko gives repeated error we can implement a circuit breaker pattern. In prod, we would be multiple instances that  is why i would centralized our logs(with runId) and metrics(run duration and amount of 429 responses). I would containerize the app and add a ci/cd pipeline with rollback option. To scale, I would run multiple api instances(necessary load balancer should be use) and keep the scheduler in a dedicated worker. Shared rate limiter might be implement. For security, I would protect /pipeline/run with auth(api key or token),restrict db access, store api keys in a secret manager.



## Q6 — Dependencies & Tooling

> List the key packages you used (beyond the ones specified in the requirements). For each one, briefly explain why you chose it over alternatives.

httpx: for coingecko requests
apscheduler: for the 30-second job instead of writing a custom scheduling loop
pydantic-settings:loading env variables
uvicorn: runs the fastapi app with simple server setup.
pytest and pytest-asyncio:for unit testing with async test support
