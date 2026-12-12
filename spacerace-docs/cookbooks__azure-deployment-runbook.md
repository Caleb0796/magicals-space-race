Source: https://mntnview-hack.durableintel.com/cookbooks/azure-deployment-runbook

Deploying to Azure Container Apps · Systems of Intelligence                        

Durable Intellıgence </> 

- Event </>

- The Sim </sim>

- Quickstart </quickstart>

- Docs & API </docs>

- Cookbooks </cookbooks>

- Resources </resources>

Search ⌘K Quickstart → </quickstart> Menu 

Event→ </>The Sim→ </sim>Quickstart→ </quickstart>Docs & API→ </docs>Cookbooks→ </cookbooks>Resources→ </resources> Search docs, schedule & actions⌘K 

← All Cookbooks </cookbooks> How-To · Microsoft Azure & Live Ops 

# Deploying to Azure Container Apps

Containerize your ground services, deploy one persistent replica on Azure Container Apps, and keep logs live for 3:00 PM demos.

Minimal Multi-Process ContainerfileBuild in ACR & Deploy to Azure Container AppsVerify Live Status & Prepare for 3:00 PM Floor Judging 

Prerequisites

- Azure CLI (`az`) signed in with your $200 hackathon voucher

- Environment variables `SPACERACE_API_TOKEN`, `ANTHROPIC_API_KEY`, and `DURABLE_API_KEY`

- Working `ground_segment/supervisor.py` exposing `GET /status` on port 8080

## Minimal Multi-Process Containerfile

Package your stream ingestor, 1 s control daemon, and Claude Fable 5.2 + Durable worker into one reproducible image with a lightweight HTTP `/status` handler.

Dockerfile · dockerfileCopy

```

FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ground_segment/ ./ground_segment/
COPY flight_sw/ ./flight_sw/
ENV PYTHONUNBUFFERED=1
ENV DB_PATH=/data/ground_segment.db
VOLUME ["/data"]
EXPOSE 8080
CMD ["python3", "-m", "ground_segment.supervisor"]
```

## Build in ACR & Deploy to Azure Container Apps

Ship a single always-on replica (`--min-replicas 1 --max-replicas 1`) so scale-to-zero never drops your WebSocket connection and two replicas never race on SQLite.

deploy_azure.sh · bashCopy

```

RG="rg-team-ground-segment"
LOC="eastus2"
ACR="acrteamspacerace01"
ENV="cae-ground-segment"
APP="ground-segment"

az group create -n "$RG" -l "$LOC"
az acr create -g "$RG" -n "$ACR" --sku Basic --admin-enabled true
az acr build -r "$ACR" -t ground-segment:v1 .

az containerapp env create -g "$RG" -n "$ENV" -l "$LOC"
az containerapp create -g "$RG" -n "$APP" --environment "$ENV" \
--image "$ACR.azurecr.io/ground-segment:v1" \
--registry-server "$ACR.azurecr.io" \
--min-replicas 1 --max-replicas 1 \
--cpu 1.0 --memory 2.0Gi \
--ingress external --target-port 8080 \
--secrets \
spacerace-token="$SPACERACE_API_TOKEN" \
anthropic-key="$ANTHROPIC_API_KEY" \
durable-key="$DURABLE_API_KEY" \
--env-vars \
SPACERACE_API_URL="$SPACERACE_API_URL" \
SPACERACE_API_TOKEN=secretref:spacerace-token \
ANTHROPIC_API_KEY=secretref:anthropic-key \
DURABLE_API_KEY=secretref:durable-key
```

## Verify Live Status & Prepare for 3:00 PM Floor Judging

Fetch your Container App FQDN, check `/status`, and keep `az containerapp logs show --follow` open alongside your versioned `flight_sw/` repo and Durable workflow traces when judges walk the floor.

verify_azure.sh · bashCopy

```

FQDN=$(az containerapp show -g "$RG" -n "$APP" --query properties.configuration.ingress.fqdn -o tsv)
curl -fsSL "https://$FQDN/status" | jq .
az containerapp logs show -g "$RG" -n "$APP" --follow
```

expected outputCopy

```

{
"healthy": true,
"stream_epoch": 1,
"last_seq": 412,
"active_workflows": 3,
"last_tick": 188
}
```

Pinning one replica on Microsoft Azure keeps your WebSocket ingestor and stream cursor alive after laptops close.

More Cookbooks 16-Tick WebSocket Ingestor & SQLite Store → </cookbooks/stream-ingestor>J2000 Ephemeris, Azimuth Corridor & Lambert TOF Workbench → </cookbooks/astrodynamics-workbench>Local 0.5 s RK4 Physics Twin & Pre-Flight HITL Pipeline → </cookbooks/local-rk4-hitl-pipeline>Hybrid Swarm: 1 s Control Plane + Claude Fable 5.2 + Durable API → </cookbooks/hybrid-swarm-architecture>Off-Earth step_site() FDIR, Thermal & Cryo Survival → </cookbooks/site-autonomy-fdir> 

Systems of Intelligence

Durable Intellıgence     

Your reading position and optional team token stay saved in this browser only.
Forget this device 
1045 La Avenida St, Mountain View, CA 94043 (Microsoft) · Directions from SF → 

#### Portal
Event & Schedule </> The Simulation </sim> Claude Code Quickstart </quickstart> Docs & Wire Protocol </docs> Ground-Segment Cookbooks </cookbooks> Partner Resources </resources> 

#### Specifications
Architecture Skill (SKILL.md) </docs/skill> Wire Protocol & Stream ICD </docs/protocol> White-Box Physics Spec </docs/physics> Onboard Flight VM & HITL </docs/flight-vm> 48-Action & Market Reference </docs/actions> 

Systems of Intelligence · Durable Intelligence, Anthropic, and Microsoft · Mountain View, CA · December 12, 2026

Continue reading:  → ✕ 

Search  Esc 

Transport from San Francisco 

## Microsoft Silicon Valley

1045 La Avenida St, Mountain View, CA 94043, United States Copy address 

Esc 

### Caltrain from San Francisco
~70 min total · Every 30 min Sat 

Board Southbound Caltrain at SF 4th & King (or 22nd St) to Mountain View Station (~58 min direct). Saturday trains around 7:55 AM or 8:25 AM get you in with time to spare before 9:30 AM doors.

Microsoft's campus is 2.2 miles north of Mountain View Station. Grab a 6-minute Uber or Lyft, hop on VTA Bus 40 (runs daily to Shoreline & Pear, 0.5 mi walk), or bring a bike on Caltrain for a 10-minute ride along the Stevens Creek Trail. Heads up: MVgo shuttles run weekdays only.

Google Maps Transit ↗ <https://www.google.com/maps/dir/?api=1&origin=San+Francisco+Caltrain+Station%2C+CA&destination=1045+La+Avenida+St%2C+Mountain+View%2C+CA+94043&travelmode=transit> Apple Maps Transit ↗ <https://maps.apple.com/?saddr=San+Francisco,+CA&daddr=1045+La+Avenida+St,+Mountain+View,+CA+94043&dirflg=r> Caltrain Schedule ↗ <https://www.caltrain.com/schedules> VTA Route 40 ↗ <https://www.vta.org/go/routes/40> 

### Driving or Rideshare from SF
~45 to 55 min via US-101 S 

Take US-101 South to the Shoreline Blvd exit and turn onto La Avenida St. Visitor parking is clearly signed off Macon Ave on the west side of campus.

Google Maps Driving ↗ <https://www.google.com/maps/dir/?api=1&origin=San+Francisco%2C+CA&destination=1045+La+Avenida+St%2C+Mountain+View%2C+CA+94043&travelmode=driving> Uber to Venue ↗ <https://m.uber.com/ul/?action=setPickup&pickup=my_location&dropoff%5Bformatted_address%5D=1045%20La%20Avenida%20St%2C%20Mountain%20View%2C%20CA%2094043&dropoff%5Bnickname%5D=Microsoft%20Silicon%20Valley> Lyft to Venue ↗ <https://ride.lyft.com/ridetype?destination%5Baddress%5D=1045%20La%20Avenida%20St%2C%20Mountain%20View%2C%20CA%2094043>
