## Sign in through the nginx of docker-compose.ha.yml (2026-12-31)

**Install** · `docker-compose.ha.yml` names its own nginx as Kazma's proxy, so people can sign in with nothing more to set.

nginx and Kazma share a small network of their own (`10.231.77.0/29`). With a load balancer in front, name both in `KAZMA_TRUSTED_PROXIES` in `.env`.
