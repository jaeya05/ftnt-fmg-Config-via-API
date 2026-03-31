#!/usr/bin/env python3
"""
Generate a sample Excel file demonstrating the expected input format
for the FortiManager Address Object Automation tool.

Run:
    python create_sample_excel.py
"""

import pandas as pd
from pathlib import Path


def main():
    """Create a sample addresses.xlsx file with example data."""

    data = [
        # Standard ipmask objects
        {
            "name": "Server_Web_01",
            "subnet": "10.10.1.10/32",
            "type": "ipmask",
            "action": "create",
            "group_name": "GRP_Web_Servers",
            "comment": "Primary web server",
        },
        {
            "name": "Server_Web_02",
            "subnet": "10.10.1.11/32",
            "type": "ipmask",
            "action": "create",
            "group_name": "GRP_Web_Servers",
            "comment": "Secondary web server",
        },
        {
            "name": "Net_DB_Tier",
            "subnet": "10.10.2.0/24",
            "type": "ipmask",
            "action": "create",
            "group_name": "GRP_DB_Servers",
            "comment": "Database tier subnet",
        },
        {
            "name": "Server_DB_01",
            "subnet": "10.10.2.10 255.255.255.255",
            "type": "ipmask",
            "action": "create",
            "group_name": "GRP_DB_Servers",
            "comment": "Primary database server",
        },
        # FQDN objects
        {
            "name": "CDN_Cloudflare",
            "subnet": "cdn.cloudflare.com",
            "type": "fqdn",
            "action": "create",
            "group_name": "GRP_External_CDN",
            "comment": "Cloudflare CDN endpoint",
        },
        {
            "name": "API_Gateway",
            "subnet": "api.example.com",
            "type": "fqdn",
            "action": "create",
            "group_name": "",
            "comment": "External API gateway",
        },
        # Object without group assignment
        {
            "name": "Net_Management",
            "subnet": "172.16.0.0/16",
            "type": "ipmask",
            "action": "create",
            "group_name": "",
            "comment": "Management network",
        },
        # Wildcard FQDN
        {
            "name": "All_Microsoft",
            "subnet": "*.microsoft.com",
            "type": "fqdn",
            "action": "create",
            "group_name": "GRP_Cloud_Services",
            "comment": "All Microsoft domains",
        },
        # Update Example
        {
            "name": "Server_Web_01",
            "subnet": "10.10.1.15/32",
            "type": "ipmask",
            "action": "update",
            "group_name": "GRP_Web_Servers",
            "comment": "Primary web server - IP Updated",
        },
        # Delete Example
        {
            "name": "Server_Web_Old",
            "subnet": "",
            "type": "",
            "action": "delete",
            "group_name": "",
            "comment": "Will be removed if exists",
        },
    ]

    df = pd.DataFrame(data)
    output_path = Path(__file__).parent / "sample_addresses.xlsx"
    df.to_excel(output_path, index=False, engine="openpyxl")

    print(f"✅ Sample Excel created: {output_path}")
    print(f"   Rows: {len(df)}")
    print(f"   Columns: {list(df.columns)}")
    print()
    print("Expected columns:")
    print("  ● name        — Address object name (required)")
    print("  ● action      — Lifecycle action: create, update, delete (optional, defaults to create)")
    print("  ● subnet      — IP/CIDR/FQDN value (required, unless action=delete)")
    print("  ● type        — Object type: ipmask, fqdn, iprange, wildcard (required, unless action=delete)")
    print("  ● group_name  — Group assignment (optional)")
    print("  ● comment     — Description (optional)")


if __name__ == "__main__":
    main()
