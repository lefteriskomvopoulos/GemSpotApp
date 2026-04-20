# GemSpot Monitoring

GemSpot serving metrics are exposed through Prometheus-compatible endpoints and visualized in Grafana.

## Services

When running `docker compose -f docker-compose.dev.yml up -d`, the monitoring stack includes:

- Prometheus at `http://localhost:9090`
- Grafana at `http://localhost:3000`
- GemSpot serving metrics at `http://localhost:8050/metrics`
- GemSpot app metrics at `http://localhost:8016/api/gemspot/metrics/`

Default Grafana credentials in development:

- Username: `admin`
- Password: `admin`

## Dashboards

Open Grafana and navigate to the `AdventureLog` folder. The `GemSpot Serving` dashboard shows:

- model loaded state
- request rate
- latency and error rate
- per-model-version traffic
- score distribution and top-k behavior
- impressions, clicks, comments
- fallback rate and negative feedback rate

## Prometheus Jobs

Prometheus scrapes:

- `ml-serving:8000/metrics`
- `server:8000/api/gemspot/metrics/`

These jobs are defined in [prometheus.yml](/Users/srikarsamudrala/Documents/Project/GemSpotApp/prometheus.yml:1).

## Chameleon Cloud

On Chameleon Cloud, expose the same ports from the VM security group:

- `8050` for direct serving inspection
- `8016` for backend metrics/API
- `9090` for Prometheus
- `3000` for Grafana

After deployment:

1. Start the stack with Docker Compose.
2. Open Grafana on port `3000`.
3. Open the `GemSpot Serving` dashboard.
4. Generate GemSpot traffic through the app or benchmark scripts.
5. Watch the panels update over time.

## Trigger Evaluation

Grafana visualizes the underlying metrics, while trigger decisions still come from:

- `GET /api/gemspot/monitoring/triggers/`
- `POST /api/gemspot/monitoring/actuate/`

Those endpoints remain the source of truth for promote / hold / rollback decisions.
