"""
Excel parser module for FortiManager address object automation.

Reads, validates, and normalizes address object data from .xlsx files.
Provides schema validation, duplicate detection within the spreadsheet,
and row-level error handling.
"""

import ipaddress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd

from logger import setup_logger

logger = setup_logger("excel_parser")

# ── Constants ────────────────────────────────────────────────────────

REQUIRED_COLUMNS = {"name", "subnet", "type"}
OPTIONAL_COLUMNS = {"group_name", "comment", "color", "associated-interface", "action"}
VALID_TYPES = {"ipmask", "fqdn", "iprange", "wildcard"}
VALID_ACTIONS = {"create", "update", "delete"}

# Column name alias map — normalize user-provided headers
COLUMN_ALIASES: Dict[str, str] = {
    "ip": "subnet",
    "subnet/ip": "subnet",
    "address": "subnet",
    "cidr": "subnet",
    "fqdn": "subnet",
    "host": "subnet",
    "obj_name": "name",
    "object_name": "name",
    "object name": "name",
    "addr_type": "type",
    "address_type": "type",
    "group": "group_name",
    "grp_name": "group_name",
    "interface": "associated-interface",
    "operation": "action",
    "cmd": "action",
}


@dataclass
class ParsedAddress:
    """Represents a validated address object parsed from Excel."""

    name: str
    subnet: str
    type: str
    action: str = "create"
    group_name: Optional[str] = None
    comment: Optional[str] = None
    color: Optional[int] = None
    associated_interface: Optional[str] = None

    def to_api_payload(self) -> Dict[str, Any]:
        """
        Convert to FortiManager API payload format.

        Returns:
            Dictionary formatted for the FMG address object API.
        """
        payload: Dict[str, Any] = {
            "name": self.name,
            "type": self.type,
        }

        if self.type == "ipmask":
            payload["subnet"] = self._normalize_subnet()
        elif self.type == "fqdn":
            payload["fqdn"] = self.subnet
        elif self.type == "iprange":
            parts = self.subnet.split("-")
            if len(parts) == 2:
                payload["start-ip"] = parts[0].strip()
                payload["end-ip"] = parts[1].strip()
        elif self.type == "wildcard":
            payload["wildcard"] = self._normalize_subnet()

        if self.comment:
            payload["comment"] = self.comment
        if self.color is not None:
            payload["color"] = self.color
        if self.associated_interface:
            payload["associated-interface"] = self.associated_interface

        return payload

    def _normalize_subnet(self) -> str:
        """
        Normalize subnet from CIDR to 'ip netmask' format for FortiManager.

        Returns:
            Subnet in 'ip netmask' format (e.g., '10.0.0.0 255.255.255.0').
        """
        val = self.subnet.strip()

        # Already in 'ip netmask' format
        if " " in val:
            return val

        # CIDR notation → ip + netmask
        if "/" in val:
            try:
                network = ipaddress.ip_network(val, strict=False)
                return f"{network.network_address} {network.netmask}"
            except ValueError:
                return val

        # Single host IP → /32
        try:
            addr = ipaddress.ip_address(val)
            return f"{addr} 255.255.255.255"
        except ValueError:
            return val


@dataclass
class ParseResult:
    """Container for the complete parse output."""

    addresses: List[ParsedAddress] = field(default_factory=list)
    skipped_rows: List[Dict[str, Any]] = field(default_factory=list)
    duplicate_rows: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    total_rows: int = 0

    @property
    def summary(self) -> str:
        return (
            f"Parse complete: {len(self.addresses)} valid, "
            f"{len(self.duplicate_rows)} duplicates, "
            f"{len(self.skipped_rows)} skipped, "
            f"{len(self.errors)} errors "
            f"(total rows: {self.total_rows})"
        )


class ExcelParser:
    """
    Parser for address object Excel files.

    Handles schema validation, data normalization, type-specific
    validation, and intra-file duplicate detection.
    """

    def __init__(self, filepath: str):
        """
        Initialize parser with the path to an Excel file.

        Args:
            filepath: Path to the .xlsx input file.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError: If the file is not an .xlsx file.
        """
        self.filepath = Path(filepath)

        if not self.filepath.exists():
            raise FileNotFoundError(f"Excel file not found: {self.filepath}")
        if self.filepath.suffix.lower() not in (".xlsx", ".xls"):
            raise ValueError(f"Expected .xlsx file, got: {self.filepath.suffix}")

        self.logger = logger

    def parse(self) -> ParseResult:
        """
        Parse the Excel file and return validated address objects.

        Returns:
            ParseResult with validated addresses, duplicates, and errors.
        """
        result = ParseResult()

        try:
            df = pd.read_excel(self.filepath, engine="openpyxl")
        except Exception as e:
            result.errors.append(f"Failed to read Excel file: {e}")
            self.logger.error(f"Failed to read Excel file '{self.filepath}': {e}")
            return result

        if df.empty:
            result.errors.append("Excel file is empty — no data rows found")
            self.logger.warning("Excel file is empty")
            return result

        # Normalize column names
        df.columns = df.columns.str.strip().str.lower()
        df.rename(columns=COLUMN_ALIASES, inplace=True)

        # Schema validation
        missing = REQUIRED_COLUMNS - set(df.columns)
        if missing:
            result.errors.append(
                f"Missing required columns: {missing}. "
                f"Found columns: {list(df.columns)}"
            )
            self.logger.error(f"Schema validation failed — missing: {missing}")
            return result

        result.total_rows = len(df)
        self.logger.info(f"Loaded {result.total_rows} rows from '{self.filepath.name}'")

        # Track seen names and subnets for intra-file dedup
        seen_names: Set[str] = set()
        seen_subnets: Set[str] = set()

        for idx, row in df.iterrows():
            row_num = idx + 2  # Excel row number (header is row 1)

            try:
                parsed = self._parse_row(row, row_num)
            except ValueError as e:
                result.skipped_rows.append({"row": row_num, "reason": str(e)})
                self.logger.warning(f"Row {row_num} skipped: {e}")
                continue

            name_lower = parsed.name.lower()
            subnet_lower = parsed.subnet.lower().strip() if parsed.subnet else ""

            if parsed.action == "create":
                if name_lower in seen_names:
                    result.duplicate_rows.append({
                        "row": row_num,
                        "name": parsed.name,
                        "reason": "Duplicate name in Excel",
                    })
                    self.logger.warning(
                        f"Row {row_num}: Duplicate name '{parsed.name}' — skipping"
                    )
                    continue

                if parsed.type == "ipmask" and subnet_lower in seen_subnets:
                    result.duplicate_rows.append({
                        "row": row_num,
                        "name": parsed.name,
                        "subnet": parsed.subnet,
                        "reason": "Duplicate subnet in Excel",
                    })
                    self.logger.warning(
                        f"Row {row_num}: Duplicate subnet '{parsed.subnet}' — skipping"
                    )
                    continue

                seen_names.add(name_lower)
                if parsed.type == "ipmask":
                    seen_subnets.add(subnet_lower)

            result.addresses.append(parsed)

        self.logger.info(result.summary)
        return result

    def _parse_row(self, row: pd.Series, row_num: int) -> ParsedAddress:
        """
        Parse and validate a single Excel row.

        Args:
            row: pandas Series representing the row.
            row_num: Excel row number for error reporting.

        Returns:
            Validated ParsedAddress object.

        Raises:
            ValueError: If the row is invalid or incomplete.
        """
        # Extract and sanitize required fields
        name = self._clean_str(row.get("name"))
        subnet = self._clean_str(row.get("subnet"))
        obj_type = self._clean_str(row.get("type"))

        if not name:
            raise ValueError("Missing or empty 'name' field")
        # Parse Action
        action = self._clean_str(row.get("action"))
        if not action:
            action = "create"
        else:
            action = action.lower()
            # Map aliases
            if action in ("add", "new"):
                action = "create"
            elif action in ("modify", "edit"):
                action = "update"
            elif action in ("remove", "del"):
                action = "delete"

            if action not in VALID_ACTIONS:
                 raise ValueError(f"Invalid action '{action}' for '{name}'. Expected: {VALID_ACTIONS}")

        # Subnet/Type validation is skipped if we are deleting an object 
        # (we only need the name, but our schema requires subnet/type. If user leaves them blank or dummy, it's fine, let's just make sure action is delete)
        if action != "delete":
            if not subnet:
                raise ValueError(f"Missing or empty 'subnet' for object '{name}'")
            if not obj_type:
                raise ValueError(f"Missing or empty 'type' for object '{name}'")

            obj_type = obj_type.lower()
            if obj_type not in VALID_TYPES:
                raise ValueError(
                    f"Invalid type '{obj_type}' for '{name}'. "
                    f"Expected: {VALID_TYPES}"
                )

            # Type-specific validation
            if obj_type == "ipmask":
                self._validate_ipmask(subnet, name)
            elif obj_type == "fqdn":
                self._validate_fqdn(subnet, name)
        else:
            # If deleting, we just need a name. Put dummy values if missing so we don't break downstream types.
            if not subnet: subnet = "127.0.0.1/32"
            if not obj_type: obj_type = "ipmask"

        # Optional fields
        group_name = self._clean_str(row.get("group_name"))
        comment = self._clean_str(row.get("comment"))
        associated_interface = self._clean_str(row.get("associated-interface"))

        color = None
        raw_color = row.get("color")
        if pd.notna(raw_color):
            try:
                color = int(raw_color)
            except (ValueError, TypeError):
                pass

        return ParsedAddress(
            name=name,
            subnet=subnet,
            type=obj_type,
            action=action,
            group_name=group_name,
            comment=comment,
            color=color,
            associated_interface=associated_interface,
        )

    @staticmethod
    def _clean_str(value: Any) -> Optional[str]:
        """Clean and validate a string value from a cell."""
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return None
        s = str(value).strip()
        return s if s else None

    @staticmethod
    def _validate_ipmask(subnet: str, name: str) -> None:
        """
        Validate an ipmask subnet value.

        Args:
            subnet: The subnet string (CIDR, IP, or 'ip netmask' format).
            name: Object name for error context.

        Raises:
            ValueError: If the subnet is not a valid IP/CIDR.
        """
        val = subnet.strip()

        # 'ip netmask' format
        if " " in val:
            parts = val.split()
            if len(parts) != 2:
                raise ValueError(f"Invalid subnet format for '{name}': '{subnet}'")
            try:
                ipaddress.ip_address(parts[0])
                ipaddress.ip_address(parts[1])
            except ValueError:
                raise ValueError(f"Invalid IP/netmask for '{name}': '{subnet}'")
            return

        # CIDR format
        if "/" in val:
            try:
                ipaddress.ip_network(val, strict=False)
            except ValueError:
                raise ValueError(f"Invalid CIDR for '{name}': '{subnet}'")
            return

        # Single host
        try:
            ipaddress.ip_address(val)
        except ValueError:
            raise ValueError(f"Invalid IP address for '{name}': '{subnet}'")

    @staticmethod
    def _validate_fqdn(fqdn: str, name: str) -> None:
        """
        Validate an FQDN value.

        Args:
            fqdn: The fully-qualified domain name.
            name: Object name for error context.

        Raises:
            ValueError: If the FQDN is clearly invalid.
        """
        if not fqdn or len(fqdn) < 3:
            raise ValueError(f"FQDN too short for '{name}': '{fqdn}'")
        if "." not in fqdn and "*" not in fqdn:
            raise ValueError(f"Invalid FQDN for '{name}': '{fqdn}' (missing domain)")
        if " " in fqdn:
            raise ValueError(f"FQDN contains spaces for '{name}': '{fqdn}'")
