# Cloud Run deployment notes

Terraform creates Cloud Run API/web services and a least-privilege runtime service account. Build and
push the two images, then supply image URLs, database/Redis URLs, and a self-managed Meilisearch URL:

```bash
terraform init
terraform apply \
  -var project_id=my-project \
  -var api_image=REGION-docker.pkg.dev/PROJECT/repo/sd4-api:TAG \
  -var web_image=REGION-docker.pkg.dev/PROJECT/repo/sd4-web:TAG \
  -var database_url='postgresql+asyncpg://...' \
  -var redis_url='rediss://...' \
  -var meili_url='https://search.internal' \
  -var meili_master_key='read-from-a-secret-store' \
  -var jwt_secret='read-from-a-secret-store'
```

This is a deployment baseline, not a complete production landing zone. Use Cloud SQL with pgvector,
Memorystore, Artifact Registry, VPC connectors, Secret Manager references, load-balancer/IAP policy,
Cloud Monitoring alerts, and GCS for blobs. The included local blob implementation writes to
`/tmp` on Cloud Run and is therefore only suitable for request-local/transitional data; implement a
GCS blob adapter before production.

Meilisearch is intentionally external. It requires durable disk and is unsuitable for Cloud Run's
ephemeral filesystem. Run it on a private GCE managed instance/group, GKE stateful workload, or
another self-managed durable platform. Restrict ingress to the VPC, use TLS, persist snapshots, and
pass its master key via Secret Manager. Workers and Beat can use additional Cloud Run services with
always-on CPU/minimum instances, but Cloud Run Jobs plus Cloud Tasks is generally a better durable
cloud execution model than long-lived Celery consumers.
