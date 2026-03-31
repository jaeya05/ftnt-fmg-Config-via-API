#!/usr/bin/env python3
"""
FortiManager Address Object Automation — Main Entry Point.

Reads address objects from an Excel file, deduplicates against FortiManager,
creates new objects, manages group assignments, and optionally triggers
policy installs.

Usage:
    python main.py --config config.yaml --excel addresses.xlsx
    python main.py --config config.yaml --excel addresses.xlsx --dry-run
    python main.py --help
"""

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from logger import setup_logger
from fmg_api import FortiManagerAPI, FortiManagerAPIError
from object_manager import ObjectManager


def load_config(config_path: str) -> Dict[str, Any]:
    """
    Load configuration from a YAML file with environment variable overrides.

    Environment variables take precedence over the config file:
        FMG_HOST, FMG_USERNAME, FMG_PASSWORD, FMG_ADOM, FMG_PORT

    Args:
        config_path: Path to the YAML config file.

    Returns:
        Merged configuration dictionary.

    Raises:
        FileNotFoundError: If the config file does not exist.
        ValueError: If required configuration keys are missing.
    """
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    with open(path, "r") as f:
        config = yaml.safe_load(f) or {}

    fmg = config.get("fortimanager", {})

    # Environment variable overrides
    fmg["host"] = os.environ.get("FMG_HOST", fmg.get("host", ""))
    fmg["username"] = os.environ.get("FMG_USERNAME", fmg.get("username", ""))
    fmg["password"] = os.environ.get("FMG_PASSWORD", fmg.get("password", ""))
    fmg["api_key"] = os.environ.get("FMG_API_KEY", fmg.get("api_key", ""))
    fmg["adom"] = os.environ.get("FMG_ADOM", fmg.get("adom", "root"))
    fmg["port"] = int(os.environ.get("FMG_PORT", fmg.get("port", 443)))
    fmg["verify_ssl"] = fmg.get("verify_ssl", False)
    fmg["timeout"] = fmg.get("timeout", 30)
    fmg["max_retries"] = fmg.get("max_retries", 3)

    config["fortimanager"] = fmg

    # Validate required fields
    required = ["host", "username"]
    missing = [k for k in required if not fmg.get(k)]
    if missing:
        raise ValueError(
            f"Missing required FortiManager config: {missing}. "
            f"Set via config.yaml or environment variables."
        )

    # Must have either password or api_key
    if not fmg.get("password") and not fmg.get("api_key"):
        raise ValueError(
            "No 'password' or 'api_key' provided. "
            "Set one in config.yaml or via FMG_PASSWORD / FMG_API_KEY env vars."
        )

    return config


def parse_arguments() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        prog="fmg-object-entry",
        description=(
            "FortiManager Address Object Automation — "
            "Import address objects from Excel into FortiManager."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --config config.yaml --excel addresses.xlsx
  %(prog)s --config config.yaml --excel addresses.xlsx --dry-run
  %(prog)s --config config.yaml --excel addresses.xlsx --install --package default
  %(prog)s --config config.yaml --excel addresses.xlsx --log-level DEBUG
        """,
    )

    parser.add_argument(
        "-c", "--config",
        required=True,
        help="Path to YAML config file (FortiManager host, credentials, ADOM)",
    )
    parser.add_argument(
        "-e", "--excel",
        required=True,
        help="Path to the .xlsx file with address objects",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Simulate operations without making any API changes",
    )
    parser.add_argument(
        "--install",
        action="store_true",
        default=False,
        help="Trigger policy install after creating objects",
    )
    parser.add_argument(
        "--package",
        default="default",
        help="Policy package name for install (default: 'default')",
    )
    parser.add_argument(
        "--device",
        default=None,
        help="Target device name for policy install (optional, installs to all if omitted)",
    )
    parser.add_argument(
        "--vdom",
        default="root",
        help="VDOM name for policy install (default: 'root')",
    )
    parser.add_argument(
        "--no-wait",
        action="store_true",
        default=False,
        help="Don't wait for the install task to complete",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="Logging verbosity level (default: INFO)",
    )
    parser.add_argument(
        "--log-dir",
        default=None,
        help="Directory for log files (default: ./logs)",
    )

    return parser.parse_args()


def main() -> int:
    """
    Main execution flow.

    Returns:
        Exit code: 0 for success, 1 for failure.
    """
    args = parse_arguments()

    # Initialize logging
    import logging
    log_level = getattr(logging, args.log_level, logging.INFO)
    logger = setup_logger("main", log_dir=args.log_dir, level=log_level)

    logger.info("=" * 60)
    logger.info("  FortiManager Address Object Automation")
    logger.info("=" * 60)

    if args.dry_run:
        logger.info("🔍 DRY RUN MODE — no changes will be made to FortiManager")

    # Load configuration
    try:
        config = load_config(args.config)
    except (FileNotFoundError, ValueError) as e:
        logger.error(f"Configuration error: {e}")
        return 1

    fmg_cfg = config["fortimanager"]
    logger.info(
        f"Target: {fmg_cfg['host']}:{fmg_cfg['port']} | ADOM: {fmg_cfg['adom']} | "
        f"SSL verify: {fmg_cfg['verify_ssl']}"
    )

    # Validate Excel file exists
    excel_path = Path(args.excel)
    if not excel_path.exists():
        logger.error(f"Excel file not found: {excel_path}")
        return 1

    # Initialize API client
    fmg = FortiManagerAPI(
        host=fmg_cfg["host"],
        username=fmg_cfg["username"],
        password=fmg_cfg.get("password", ""),
        api_key=fmg_cfg.get("api_key", ""),
        adom=fmg_cfg["adom"],
        port=fmg_cfg["port"],
        verify_ssl=fmg_cfg["verify_ssl"],
        timeout=fmg_cfg["timeout"],
        max_retries=fmg_cfg["max_retries"],
    )

    start_time = time.time()

    try:
        # Authenticate
        if not args.dry_run:
            logger.info("Connecting to FortiManager...")
            fmg.login()
        else:
            logger.info("[DRY RUN] Skipping FortiManager authentication")

        # Process objects
        manager = ObjectManager(fmg=fmg, dry_run=args.dry_run)
        stats = manager.process_excel(str(excel_path))

        # Policy install
        if args.install and stats.objects_created > 0:
            logger.info("Triggering policy install...")
            manager.install_policy(
                package_name=args.package,
                device_name=args.device,
                vdom=args.vdom,
                wait=not args.no_wait,
            )
        elif args.install and stats.objects_created == 0:
            logger.info("No new objects created — skipping policy install")

        # Final summary
        elapsed = time.time() - start_time
        logger.info(f"Completed in {elapsed:.1f}s")

        if stats.objects_failed > 0:
            logger.warning(
                f"⚠  {stats.objects_failed} object(s) failed — check logs for details"
            )
            return 1

        return 0

    except FortiManagerAPIError as e:
        logger.error(f"FortiManager API error: {e}")
        return 1
    except KeyboardInterrupt:
        logger.warning("Interrupted by user")
        return 130
    except Exception as e:
        logger.critical(f"Unexpected error: {e}", exc_info=True)
        return 1
    finally:
        # Always attempt logout
        if not args.dry_run and fmg.session_token:
            try:
                fmg.logout()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
