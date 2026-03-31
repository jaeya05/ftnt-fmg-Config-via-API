# FortiManager Address Object Automation

Production-grade Python automation for importing firewall address objects from Excel into FortiManager via JSON-RPC API.

---

## Features

- **Excel Input** — Read address objects from `.xlsx` with schema validation and column alias support
- **Duplicate Detection** — Deduplicate within Excel *and* against existing FortiManager objects (by name + subnet)
- **Address Groups** — Auto-create or update groups from Excel `group_name` column
- **Policy Install** — Trigger config push to FortiGates with task status tracking
- **Dry-Run Mode** — Simulate the full pipeline without touching FortiManager
- **Credential Security** — Environment variable overrides, masked logging, SSL toggle
- **Structured Logging** — Colored console output + timestamped file logs with credential redaction
- **CLI Interface** — Full argparse CLI with all options exposed

## Project Structure

```
objectentry/
├── main.py                  # CLI entry point & orchestration
├── fmg_api.py               # FortiManager JSON-RPC API wrapper
├── excel_parser.py          # Excel reader with validation & dedup
├── object_manager.py        # Object creation & group management logic
├── logger.py                # Dual-output structured logger
├── config.yaml              # Configuration file (credentials, ADOM)
├── requirements.txt         # Python dependencies
├── create_sample_excel.py   # Helper to generate sample input
├── sample_addresses.xlsx    # Example input file
└── logs/                    # Auto-created log directory
```

## Quick Start

### 1. Install Dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure FortiManager Connection

Edit `config.yaml`:

```yaml
fortimanager:
  host: "192.168.1.100"
  port: 443
  username: "api_user"
  password: "your_password"
  adom: "root"
  verify_ssl: false
```

Or use environment variables (takes precedence):

```bash
export FMG_HOST="192.168.1.100"
export FMG_USERNAME="api_user"
export FMG_PASSWORD="your_password"
export FMG_ADOM="root"
```

### 3. Prepare Your Excel File

Use the sample generator or create your own `.xlsx` with these columns:

| Column | Required | Description |
|---|---|---|
| `name` | ✅ | Address object name |
| `subnet` | ✅ | IP/CIDR, FQDN, or `ip netmask` value |
| `type` | ✅ | `ipmask`, `fqdn`, `iprange`, or `wildcard` |
| `group_name` | ❌ | Group to assign this object to |
| `comment` | ❌ | Description |
| `color` | ❌ | FortiManager color code |
| `associated-interface` | ❌ | Interface binding |

Generate a sample file:

```bash
python create_sample_excel.py
```

### 4. Run

**Dry run (recommended first):**

```bash
python main.py --config config.yaml --excel sample_addresses.xlsx --dry-run
```

**Live execution:**

```bash
python main.py --config config.yaml --excel addresses.xlsx
```

**With policy install:**

```bash
python main.py --config config.yaml --excel addresses.xlsx --install --package default
```

## CLI Options

```
Usage: python main.py [OPTIONS]

Required:
  -c, --config CONFIG      Path to YAML config file
  -e, --excel EXCEL        Path to .xlsx input file

Optional:
  --dry-run                Simulate without API changes
  --install                Trigger policy install after object creation
  --package PACKAGE        Policy package name (default: 'default')
  --device DEVICE          Target device for install (default: all)
  --vdom VDOM              VDOM name (default: 'root')
  --no-wait                Don't wait for install task completion
  --log-level LEVEL        DEBUG | INFO | WARNING | ERROR (default: INFO)
  --log-dir DIR            Log file directory (default: ./logs)
```

## Supported Address Types

| Type | Subnet Format | Example |
|---|---|---|
| `ipmask` | CIDR, IP, or `ip netmask` | `10.0.0.0/24`, `10.0.0.1`, `10.0.0.0 255.255.255.0` |
| `fqdn` | Domain name or wildcard | `api.example.com`, `*.microsoft.com` |
| `iprange` | Start-End IPs | `10.0.0.1-10.0.0.50` |
| `wildcard` | Wildcard IP mask | `10.0.0.0/255.255.0.255` |

## Duplicate Detection

The tool detects duplicates at two levels:

1. **Within Excel** — Skips rows with duplicate names or duplicate subnets
2. **Against FortiManager** — Queries existing objects before creating, skips any name or subnet match

Both are logged clearly in the output and log files.

## Logging

- **Console**: Colorized, compact format
- **Log files**: Detailed with timestamps, saved to `./logs/`
- **Credential masking**: Passwords and session tokens are automatically redacted in all log output

## Security

- Credentials can be set via environment variables instead of the config file
- All sensitive data (passwords, session tokens) is masked in logs
- SSL verification can be toggled for lab vs. production environments
- Session cleanup (logout) runs in the `finally` block — always executed

## Error Handling

- Excel schema validation with actionable error messages
- IP/CIDR format validation per row
- API retry with exponential backoff (configurable)
- Graceful failure — partial success is reported in the summary
- Individual object failures don't halt the entire batch
