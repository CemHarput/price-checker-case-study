# Answers

## Q1 — MongoDB Schema Design

> Describe the schema/collection structure you chose for storing price data. Why did you design it this way? What trade-offs did you consider (e.g. document size, query patterns, indexing)?

There are 2 collection(prices and pipeline_runs) in our system. Price collection is a time series collection.Old record is deleting according to the PRICE_RETENTION_DAYS value.

## Q2 — Scheduling Approach

> What library or mechanism did you use for scheduling the pipeline (e.g., setInterval, a job queue, something else)? Why did you pick that over the alternatives? What would you change if this needed to run across multiple instances?



## Q3 — Data Quality & Edge Cases

> What data quality issues did you anticipate or encounter? How does your code handle them? Give at least two concrete examples.



## Q4 — Testing Strategy

> Describe your testing approach. What did you prioritise testing and why? If you had more time, what additional tests would you add?



## Q5 — Production Readiness

> If this service were going to production, what would you add or change? Think about: error handling, logging, monitoring, deployment, scaling, security.



## Q6 — Dependencies & Tooling

> List the key packages you used (beyond the ones specified in the requirements). For each one, briefly explain why you chose it over alternatives.


