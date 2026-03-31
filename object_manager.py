"""
Object manager module for FortiManager address object automation.

Orchestrates the end-to-end workflow of reading objects from Excel,
deduplicating against FortiManager's existing inventory, creating
new objects, managing groups, and triggering policy installs.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from logger import setup_logger
from fmg_api import FortiManagerAPI, FortiManagerAPIError
from excel_parser import ExcelParser, ParsedAddress, ParseResult

logger = setup_logger("object_manager")


@dataclass
class ProcessingStats:
    """Tracks the outcome of the entire processing run."""

    objects_created: int = 0
    objects_updated: int = 0
    objects_deleted: int = 0
    objects_skipped_duplicate: int = 0
    objects_skipped_existing: int = 0
    objects_failed: int = 0
    groups_created: int = 0
    groups_updated: int = 0
    groups_failed: int = 0
    install_triggered: bool = False
    install_task_id: Optional[int] = None

    created_names: List[str] = field(default_factory=list)
    skipped_names: List[str] = field(default_factory=list)
    failed_names: List[Dict[str, str]] = field(default_factory=list)

    def summary(self) -> str:
        lines = [
            "═" * 60,
            "  PROCESSING SUMMARY",
            "═" * 60,
            f"  Objects created:           {self.objects_created}",
            f"  Objects updated:           {self.objects_updated}",
            f"  Objects deleted:           {self.objects_deleted}",
            f"  Objects skipped (existing): {self.objects_skipped_existing}",
            f"  Objects skipped (dupe):     {self.objects_skipped_duplicate}",
            f"  Objects failed:            {self.objects_failed}",
            f"  Groups created:            {self.groups_created}",
            f"  Groups updated:            {self.groups_updated}",
            f"  Groups failed:             {self.groups_failed}",
            f"  Install triggered:         {self.install_triggered}",
        ]
        if self.install_task_id:
            lines.append(f"  Install task ID:           {self.install_task_id}")
        lines.append("═" * 60)
        return "\n".join(lines)


class ObjectManager:
    """
    Manages the lifecycle of address objects and groups in FortiManager.

    Coordinates between the Excel parser and the FMG API client to
    ensure idempotent, deduplicated object creation and group management.
    """

    def __init__(
        self,
        fmg: FortiManagerAPI,
        dry_run: bool = False,
    ):
        """
        Initialize the object manager.

        Args:
            fmg: Authenticated FortiManagerAPI instance.
            dry_run: If True, simulate operations without making API calls.
        """
        self.fmg = fmg
        self.dry_run = dry_run
        self.logger = logger
        self.stats = ProcessingStats()

        # Cache of existing objects loaded from FMG
        self._existing_objects: Dict[str, Dict[str, Any]] = {}
        self._existing_groups: Dict[str, Dict[str, Any]] = {}
        self._existing_subnets: Set[str] = set()

    def load_existing_objects(self) -> None:
        """
        Fetch and cache all existing address objects and groups from FortiManager.
        Used for deduplication before creating new objects.
        """
        self.logger.info("Loading existing objects from FortiManager...")

        try:
            objects = self.fmg.get_address_objects()
            for obj in objects:
                name = obj.get("name", "")
                self._existing_objects[name.lower()] = obj

                # Build subnet index for value-based dedup
                subnet = obj.get("subnet")
                if subnet:
                    if isinstance(subnet, list) and len(subnet) == 2:
                        # FMG returns subnet as [ip, netmask]
                        self._existing_subnets.add(
                            f"{subnet[0]} {subnet[1]}".lower()
                        )
                    elif isinstance(subnet, str):
                        self._existing_subnets.add(subnet.lower())

            self.logger.info(
                f"Cached {len(self._existing_objects)} existing address objects, "
                f"{len(self._existing_subnets)} unique subnets"
            )

        except FortiManagerAPIError as e:
            self.logger.error(f"Failed to load existing objects: {e}")
            raise

        try:
            groups = self.fmg.get_address_groups()
            for grp in groups:
                name = grp.get("name", "")
                self._existing_groups[name.lower()] = grp

            self.logger.info(
                f"Cached {len(self._existing_groups)} existing address groups"
            )

        except FortiManagerAPIError as e:
            self.logger.error(f"Failed to load existing groups: {e}")
            raise

    def is_name_duplicate(self, name: str) -> bool:
        """Check if an object name already exists in FortiManager."""
        return name.lower() in self._existing_objects

    def is_subnet_duplicate(self, subnet: str) -> bool:
        """Check if a subnet value already exists in FortiManager."""
        return subnet.lower().strip() in self._existing_subnets

    def process_excel(self, filepath: str) -> ProcessingStats:
        """
        End-to-end processing: parse Excel → deduplicate → create objects → manage groups.

        Args:
            filepath: Path to the input .xlsx file.

        Returns:
            ProcessingStats with detailed outcome data.
        """
        self.stats = ProcessingStats()

        # Step 1: Parse Excel
        self.logger.info(f"Parsing Excel file: {filepath}")
        parser = ExcelParser(filepath)
        parse_result = parser.parse()

        if parse_result.errors:
            for error in parse_result.errors:
                self.logger.error(f"Parse error: {error}")
            return self.stats

        self.stats.objects_skipped_duplicate = len(parse_result.duplicate_rows)

        # Step 2: Load existing FMG objects for dedup (skip in dry-run)
        if not self.dry_run:
            self.load_existing_objects()
        else:
            self.logger.info("[DRY RUN] Skipping existing object load from FortiManager")

        # Step 3: Process each parsed address
        group_assignments: Dict[str, List[str]] = {}  # group_name → [member_names]

        for addr in parse_result.addresses:
            self.logger.info(f"Processing: {addr.name} (action: {addr.action}, type: {addr.type}, subnet: {addr.subnet})")

            # Route by action
            if addr.action == "delete":
                if not self.is_name_duplicate(addr.name) and not self.dry_run:
                    self.logger.info(f"⏭  '{addr.name}' does not exist — skipping delete")
                    self.stats.objects_skipped_existing += 1
                else:
                    self._delete_address_object(addr)
                continue

            if addr.action == "update":
                if not self.is_name_duplicate(addr.name) and not self.dry_run:
                    self.logger.warning(f"⏭  '{addr.name}' does not exist — cannot update. Consider 'create'")
                    self.stats.objects_failed += 1
                else:
                    success = self._update_address_object(addr)
                    if success and addr.group_name:
                        group_assignments.setdefault(addr.group_name, []).append(addr.name)
                continue

            # Standard Create Action
            # Check FMG-level duplicates
            if self.is_name_duplicate(addr.name):
                self.logger.info(
                    f"⏭  '{addr.name}' already exists in FortiManager — skipping"
                )
                self.stats.objects_skipped_existing += 1
                self.stats.skipped_names.append(addr.name)

                # Still track group assignment for existing objects
                if addr.group_name:
                    group_assignments.setdefault(addr.group_name, []).append(addr.name)
                continue

            if addr.type == "ipmask":
                normalized = addr._normalize_subnet()
                if self.is_subnet_duplicate(normalized):
                    self.logger.info(
                        f"⏭  Subnet '{addr.subnet}' for '{addr.name}' already "
                        f"exists in FortiManager — skipping"
                    )
                    self.stats.objects_skipped_existing += 1
                    self.stats.skipped_names.append(addr.name)
                    if addr.group_name:
                        group_assignments.setdefault(addr.group_name, []).append(addr.name)
                    continue

            # Create the object
            success = self._create_address_object(addr)

            if success and addr.group_name:
                group_assignments.setdefault(addr.group_name, []).append(addr.name)

        # Step 4: Process group assignments
        if group_assignments:
            self._process_groups(group_assignments)

        self.logger.info(self.stats.summary())
        return self.stats

    def _create_address_object(self, addr: ParsedAddress) -> bool:
        """
        Create a single address object in FortiManager.

        Args:
            addr: The parsed address to create.

        Returns:
            True if created successfully, False otherwise.
        """
        payload = addr.to_api_payload()

        if self.dry_run:
            self.logger.info(f"[DRY RUN] Would create: {addr.name} → {payload}")
            self.stats.objects_created += 1
            self.stats.created_names.append(addr.name)
            return True

        try:
            self.fmg.create_address_object(payload)
            self.stats.objects_created += 1
            self.stats.created_names.append(addr.name)
            self.logger.info(f"✅ Created address object: {addr.name}")

            # Update local cache
            self._existing_objects[addr.name.lower()] = payload
            if addr.type == "ipmask":
                normalized = addr._normalize_subnet()
                self._existing_subnets.add(normalized.lower())

            return True

        except FortiManagerAPIError as e:
            self.stats.objects_failed += 1
            self.stats.failed_names.append({"name": addr.name, "error": str(e)})
            self.logger.error(f"❌ Failed to create '{addr.name}': {e}")
            return False

    def _update_address_object(self, addr: ParsedAddress) -> bool:
        """
        Update an existing address object in FortiManager.
        """
        payload = addr.to_api_payload()

        if self.dry_run:
            self.logger.info(f"[DRY RUN] Would update: {addr.name} → {payload}")
            self.stats.objects_updated += 1
            return True

        try:
            self.fmg.update_address_object(addr.name, payload)
            self.stats.objects_updated += 1
            self.logger.info(f"✅ Updated address object: {addr.name}")

            # Update local cache
            self._existing_objects[addr.name.lower()] = payload
            if addr.type == "ipmask":
                normalized = addr._normalize_subnet()
                self._existing_subnets.add(normalized.lower())

            return True

        except FortiManagerAPIError as e:
            self.stats.objects_failed += 1
            self.stats.failed_names.append({"name": addr.name, "error": str(e)})
            self.logger.error(f"❌ Failed to update '{addr.name}': {e}")
            return False

    def _delete_address_object(self, addr: ParsedAddress) -> bool:
        """
        Delete an existing address object in FortiManager.
        """
        if self.dry_run:
            self.logger.info(f"[DRY RUN] Would delete: {addr.name}")
            self.stats.objects_deleted += 1
            return True

        try:
            self.fmg.delete_address_object(addr.name)
            self.stats.objects_deleted += 1
            self.logger.info(f"✅ Deleted address object: {addr.name}")
            
            # Remove from local cache
            self._existing_objects.pop(addr.name.lower(), None)
            
            return True

        except FortiManagerAPIError as e:
            self.stats.objects_failed += 1
            self.stats.failed_names.append({"name": addr.name, "error": str(e)})
            self.logger.error(f"❌ Failed to delete '{addr.name}': {e}")
            return False

    def _process_groups(self, group_assignments: Dict[str, List[str]]) -> None:
        """
        Create or update address groups with their member assignments.

        Args:
            group_assignments: Mapping of group names to member object names.
        """
        self.logger.info(f"Processing {len(group_assignments)} group assignment(s)...")

        for group_name, members in group_assignments.items():
            self.logger.info(
                f"Group '{group_name}': assigning {len(members)} member(s)"
            )

            existing_group = self._existing_groups.get(group_name.lower())

            if existing_group:
                self._update_existing_group(group_name, existing_group, members)
            else:
                self._create_new_group(group_name, members)

    def _update_existing_group(
        self,
        group_name: str,
        existing_group: Dict[str, Any],
        new_members: List[str],
    ) -> None:
        """
        Append new members to an existing group, avoiding duplicates.

        Args:
            group_name: Name of the existing group.
            existing_group: Current group data from FortiManager.
            new_members: List of member names to add.
        """
        current_members = existing_group.get("member", [])

        # Normalize current members — FMG may return list of strings or list of dicts
        if current_members and isinstance(current_members[0], dict):
            current_set = {m.get("name", "").lower() for m in current_members}
            current_list = [m.get("name", "") for m in current_members]
        else:
            current_set = {str(m).lower() for m in current_members}
            current_list = [str(m) for m in current_members]

        # Merge, skipping duplicates
        members_to_add = [m for m in new_members if m.lower() not in current_set]

        if not members_to_add:
            self.logger.info(
                f"All members already exist in group '{group_name}' — no update needed"
            )
            return

        updated_members = current_list + members_to_add
        self.logger.info(
            f"Updating group '{group_name}': adding {len(members_to_add)} new member(s) "
            f"(total: {len(updated_members)})"
        )

        if self.dry_run:
            self.logger.info(
                f"[DRY RUN] Would update group '{group_name}' with: {updated_members}"
            )
            self.stats.groups_updated += 1
            return

        try:
            self.fmg.update_address_group(group_name, updated_members)
            self.stats.groups_updated += 1
            self.logger.info(f"✅ Updated group: {group_name}")
        except FortiManagerAPIError as e:
            self.stats.groups_failed += 1
            self.logger.error(f"❌ Failed to update group '{group_name}': {e}")

    def _create_new_group(self, group_name: str, members: List[str]) -> None:
        """
        Create a new address group with the given members.

        Args:
            group_name: Name for the new group.
            members: List of member address object names.
        """
        # Deduplicate members
        seen: Set[str] = set()
        unique_members: List[str] = []
        for m in members:
            if m.lower() not in seen:
                seen.add(m.lower())
                unique_members.append(m)

        self.logger.info(
            f"Creating new group '{group_name}' with {len(unique_members)} member(s)"
        )

        if self.dry_run:
            self.logger.info(
                f"[DRY RUN] Would create group '{group_name}' with: {unique_members}"
            )
            self.stats.groups_created += 1
            return

        try:
            self.fmg.create_address_group(
                name=group_name,
                members=unique_members,
                comment=f"Auto-created by FMG automation",
            )
            self.stats.groups_created += 1
            self.logger.info(f"✅ Created group: {group_name}")
        except FortiManagerAPIError as e:
            self.stats.groups_failed += 1
            self.logger.error(f"❌ Failed to create group '{group_name}': {e}")

    def install_policy(
        self,
        package_name: str = "default",
        device_name: Optional[str] = None,
        vdom: str = "root",
        wait: bool = True,
    ) -> Optional[int]:
        """
        Trigger a policy install to push configuration to FortiGates.

        Args:
            package_name: Policy package to install.
            device_name: Specific device target (optional).
            vdom: VDOM name.
            wait: Whether to wait for the install task to complete.

        Returns:
            Task ID if install was triggered, None otherwise.
        """
        if self.dry_run:
            self.logger.info(
                f"[DRY RUN] Would install policy package '{package_name}'"
            )
            self.stats.install_triggered = True
            return None

        self.logger.info(f"Triggering policy install: package='{package_name}'")

        try:
            result = self.fmg.install_policy_package(
                package_name=package_name,
                device_name=device_name,
                vdom=vdom,
            )

            task_id = result.get("data", {}).get("task")
            if task_id:
                self.stats.install_triggered = True
                self.stats.install_task_id = task_id
                self.logger.info(f"Install task queued: ID {task_id}")

                if wait:
                    self.logger.info("Waiting for install to complete...")
                    self.fmg.wait_for_task(task_id)
                    self.logger.info(f"✅ Policy install completed (task {task_id})")

                return task_id
            else:
                self.logger.warning("Install triggered but no task ID returned")
                return None

        except FortiManagerAPIError as e:
            self.logger.error(f"❌ Policy install failed: {e}")
            return None
