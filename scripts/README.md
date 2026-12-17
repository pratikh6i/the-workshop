# Repository Utility Scripts 🛠️

This directory contains automation and operational utility scripts for **The Workshop**.

---

## 🛡️ Cloud Security & Auditing

### `scc_csv_to_excel_cleaner.py` 📊⚡
High-speed, multi-threaded **SCC Raw CSV → Clean Excel (`.xlsx`) Converter** for **all** SCC finding categories (OS/Software vulnerabilities, Public IP, IAM, Firewall, Threat, Misconfigurations).

- **macOS Multi-File Picker**: Opens native Finder dialog (hold `⌘ Command` to select multiple raw CSVs at once), or pass `--csv file1.csv file2.csv`.
- **Column & Empty-Column Cleanup**: Retains required SCC columns with normalized `Project Name` first, and automatically removes any 100% empty columns in parallel.
- **Multi-Sheet Output**: Generates `Executive_Summary`, `All_Findings`, and separate formatted project-wise tabs, then prints the final `.xlsx` path.

#### Usage:
```bash
# Open macOS Finder multi-file picker
python3 scripts/scc_csv_to_excel_cleaner.py

# Or pass CSV files directly
python3 scripts/scc_csv_to_excel_cleaner.py --csv export1.csv export2.csv
```

---

### `gke_upgrade_audit.py` ☸️🛡️
Comprehensive, **strictly read-only** Google Kubernetes Engine (GKE) Cluster Upgrade & Health Audit Engine.

- **Topology & Version Audit**: Inspects clusters across target projects, retrieving control plane versions, node pool versions, and auto-upgrade (`management.autoUpgrade`) settings.
- **Version Drift Detection**: Evaluates version alignment between control plane and node pools, flagging `MISMATCH DETECTED` if pools trail master.
- **Upgrade History Timeline**: Pulls chronological GKE operation logs (`UPGRADE_MASTER`, `UPGRADE_NODES`), parsing the last successful upgrade timestamp (in IST) and a timeline of the last 5 operations (`[YYYY-MM-DD] UPGRADE➔DONE`).
- **Edge-Case Protected**: Uses absolute target link parsing to prevent substring collision across similarly-named clusters.

#### Usage:
```bash
python3 scripts/gke_upgrade_audit.py
```

---

### `logpull.py` ⭐
High-performance, quota-aware, and resumable **Bulk Cloud Logging reader**.

- **Reliability**: Self-paces to 50 requests/min (under GCP's 60 req/min quota) with exponential backoff on HTTP 429 and 5xx errors.
- **Observability**: Live terminal dashboard with progress bar, percentage, rate (entries/sec), request pacing, and estimated time to completion (ETA).
- **Crash-Resilience**: Continually flushes progress to disk (`.state.json` and `.jsonl.part`). Supports resuming interrupted jobs with `--resume` without data loss or duplicates.
- **Output Format**: Final output matches `gcloud logging read --format=json` (standard JSON array of `LogEntry` objects).

#### Usage:
```bash
# Pull Cloud Armor rate-limiting / security logs
python3 scripts/logpull.py \
  --project YOUR_PROJECT_ID \
  --filter 'resource.type="http_load_balancer" AND status>=400' \
  --days 30 \
  --limit 200000 \
  --out gcp_logs.json

# Resume interrupted run
python3 scripts/logpull.py \
  --project YOUR_PROJECT_ID \
  --filter 'resource.type="http_load_balancer" AND status>=400' \
  --days 30 \
  --limit 200000 \
  --out gcp_logs.json \
  --resume
```

---

### `iam_principal_hierarchy_roles_report.py` 🛡️⭐
Enterprise-scale, **strictly read-only** GCP IAM Principal Hierarchy & Role Inheritance Auditor.

- **Full Ancestry Trace**: Traces `Organization Node --> Folder --> Subfolder(s) --> Project` for every IAM principal (Users, Service Accounts, Groups, Domains, Workload Identity).
- **Clear Role Separation**:
  - `Roles Aggregated`: Complete union of all effective roles at project level.
  - `roles (At org level)`: Roles inherited from the Organization node (with Org ID).
  - `Role (at folder level with folder ID in the bracket)`: Roles inherited from parent folders (with bracketed Folder ID & display name).
  - `Roles (Direct Project Level)`: Roles granted directly on the project's own IAM policy.
- **Safety**: Hardcoded `_assert_readonly` block prevents any command containing mutating verbs.
- **Speed**: Caches Folder and Org policies in memory across threads, skipping thousands of duplicate API requests.

#### Usage:
```bash
# Interactive mode (prompts for Org ID, Folder ID, or Projects)
python3 scripts/iam_principal_hierarchy_roles_report.py

# Entire organization scan
python3 scripts/iam_principal_hierarchy_roles_report.py --org-id YOUR_ORG_ID --workers 16

# Audit a specific folder tree recursively
python3 scripts/iam_principal_hierarchy_roles_report.py --folder-id YOUR_FOLDER_ID

# Filter for a specific user or service account
python3 scripts/iam_principal_hierarchy_roles_report.py --org-id YOUR_ORG_ID --principal user@example.com
```

---

### `org_public_ip_security_architect_audit.py` 🛡️⚡
Enterprise-scale, **strictly read-only**, ultra-high-speed multi-threaded GCP Cloud Security Architecture Auditor for Compute Engine VM instances.

- **Fastest in the Fleet**: Features short-circuit evaluation, fast DNS PTR timeouts, and high-concurrency worker threads. Automatically filters out system projects (`sys-*`) and detects disabled Compute APIs without stalling.
- **Deep Security Architecture Assessment**:
  - **Exposure**: Differentiates between Static Reserved vs Ephemeral Dynamic IPs, and RUNNING vs STOPPED instances (stopping accessConfig leaks).
  - **Ingress Attack Surface**: Scans project ingress firewall rules to alert on open `0.0.0.0/0` exposure for SSH (22), RDP (3389), or all ports.
  - **Lateral Movement & Blast Radius**: Inspects attached Service Accounts and evaluates project-level IAM roles and API scopes to quantify compromise blast radius.
  - **Reverse DNS (PTR)**: Performs automated PTR resolution to verify if public IPs map to external hostnames/domains.
  - **System Hardening**: Checks block-project-ssh-keys, serial port status, Shielded VM (Secure Boot, vTPM, Integrity Monitoring), and OS Config status.
- **Customer Review Template Ready**: Directly outputs 25 columns matching enterprise audit spreadsheets.

#### Usage:
```bash
# Interactive mode (prompts for Org ID)
python3 scripts/org_public_ip_security_architect_audit.py

# Non-interactive entire organization audit (high concurrency)
python3 scripts/org_public_ip_security_architect_audit.py --org-id YOUR_ORG_ID --workers 20

# Target specific projects
python3 scripts/org_public_ip_security_architect_audit.py --projects prd-project-1,prd-project-2

# Target specific folder
python3 scripts/org_public_ip_security_architect_audit.py --folder-id YOUR_FOLDER_ID
```

---

### `enrich_scc_public_ip_vms.py`
Enriches exported Security Command Center (SCC) findings CSVs (specifically `PUBLIC_IP_ADDRESS` findings) with live GCP metadata.

- **Enrichment**: Adds Static vs Ephemeral status, Reverse DNS PTR hostname, attached Service Account, Project-wide SSH keys blocking, and automated remediation action plans.
- **Usage**:
```bash
python3 scripts/enrich_scc_public_ip_vms.py --scc-csv scc_findings.csv -o enriched_scc_findings.csv
```

---

### `gcp_api_key_asset_scanner.py`
Enterprise-scale, **strictly read-only** GCP API Key Inventory script powered by **Google Cloud Asset Inventory (`searchAllResources`)**.

- **Speed**: Fetches 500 API keys per page across whole organizations or folders in seconds, avoiding N+1 project API call rate limits.
- **Safety**: Strictly read-only (`roles/cloudasset.viewer`, GET requests only).
- **Security Analysis**: Detects unrestricted APIs, unrestricted application types (IP, referrer, Android/iOS), key age, and 90-day rotation alerts.
- **Dual Export**: Exports to CSV and auto-formatted Excel (`.xlsx` with freeze panes and filters).

#### Usage:
```bash
# Scan entire organization
python3 scripts/gcp_api_key_asset_scanner.py --org-id YOUR_ORG_ID

# Scan specific folder
python3 scripts/gcp_api_key_asset_scanner.py --folder-id YOUR_FOLDER_ID

# Custom rotation threshold and timezone
python3 scripts/gcp_api_key_asset_scanner.py --org-id YOUR_ORG_ID --rotation-days 60 --tz UTC
```

---

### `get_org_firewalls.py`
High-speed, **strictly read-only** GCP Organization Firewall Inventory script.

- **Speed**: Uses Google Cloud Asset Inventory (`gcloud asset search-all-resources`) with multithreaded fetching to retrieve rules across hundreds of projects in seconds.
- **Safety**: 100% read-only (`roles/cloudasset.viewer`).
- **Complete Mapping**: Maps rules to their attached **VPC Network Name**, project ID, project name, location, and labels (`Customer`, `Domain`, `Platform`).

#### Usage:
```bash
# Table output
python3 scripts/get_org_firewalls.py --org-id YOUR_ORG_ID

# Export directly to CSV
python3 scripts/get_org_firewalls.py --org-id YOUR_ORG_ID --format csv > firewalls.csv

# Target a specific folder
python3 scripts/get_org_firewalls.py --folder-id YOUR_FOLDER_ID --format csv > folder_firewalls.csv
```

---

### `get_org_firewalls.sh`
Lightweight Bash + `jq` equivalent of the firewall inventory script for environments without Python.

#### Usage:
```bash
./scripts/get_org_firewalls.sh YOUR_ORG_ID
```

---

## 📝 Content Generation

### `new-day.js`
Generates starter MDX scaffolding for a new daily workshop module.

#### Usage:
```bash
node scripts/new-day.js <day-number> "<title>"
```
