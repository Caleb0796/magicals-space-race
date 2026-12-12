# Azure ledger mirror (MagicalS, co-38557)

Created 2026-12-12 ~13:33 PST. Region: West US. Subscription "Azure subscription 1", resource group `hack-rg`.

## What runs where
- Container app `feed-magicals` in the shared environment `cae-ground` (SZX's env; quota is 1 env, do not create another).
  0.25 vCPU / 0.5 GiB, Consumption, min = max = 1 replica, no ingress (not reachable from outside).
- Image: `<acr-name>.azurecr.io/ground-match:ae0890c2e34a`, the same image as SZX's `ground-match`. Pulled via the app's system identity + an AcrPull role on the ACR (left behind on delete, harmless).
- It runs `deploy/cloud_feed.py`: it polls the free `GET /v1/company/stream` with the MagicalS token and makes no game actions.
- Writes to database `magicals` on `<azure-pg-host>`, in tables `cloud_feed` (epoch, seq, tick, kind, data) and `cloud_meta`.
  SZX's data stays in database `postgres` and is untouched.
- Secrets live only in the app: `spacerace-token` and `pg-dsn`. The PG password is in the macOS Keychain (`-a ground -s <keychain-item>`).
- The mirror starts at seq 1408 (stream buffer at start); seq 1-1407 exist only in the local ledger.

## Check it
    az containerapp show -g hack-rg -n feed-magicals --query properties.runningStatus -o tsv
    az containerapp logs show -g hack-rg -n feed-magicals --tail 20 --format text   # "stored N packets", no "receiver error"
    PGPASSWORD="$(security find-generic-password -a ground -s <keychain-item> -w)" psql \
      "host=<azure-pg-host> user=ground dbname=magicals sslmode=require" \
      -Atc "select count(*), max(seq), max(tick) from cloud_feed"
Compare with the local ledger: `psql -h localhost -p 55433 -U match -d spacerace_magicals -Atc "select max(seq), max(tick) from stream_packets"`.

## Stop it
- Pause (no ingress or scale rule, so it stays at 0): `az containerapp update -g hack-rg -n feed-magicals --min-replicas 0`; resume with `--min-replicas 1`.
- Remove: `az containerapp delete -g hack-rg -n feed-magicals --yes`.
- Remove the data (irreversible): `DROP DATABASE magicals;` connected to `postgres`.

## Cost
0.25 vCPU + 0.5 GiB always on, Consumption plan: roughly $0.6/day ($18/month list price, before the monthly free grant).
The PG server (B1ms) is shared with SZX and costs nothing extra. The app uses 0.25 of the 4 regional vCPUs.
