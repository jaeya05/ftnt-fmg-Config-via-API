"""
FortiManager JSON-RPC API wrapper module.

Provides session-managed, retry-resilient API communication with
FortiManager for firewall address object and group management.
"""

import json
import time
import urllib3
from typing import Any, Dict, List, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from logger import setup_logger

# Suppress InsecureRequestWarning for lab environments
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class FortiManagerAPIError(Exception):
    """Custom exception for FortiManager API errors."""

    def __init__(self, message: str, status_code: int = -1, url: str = ""):
        self.status_code = status_code
        self.url = url
        super().__init__(f"[FMG API Error {status_code}] {message} (endpoint: {url})")


class FortiManagerAPI:
    """
    FortiManager JSON-RPC API client with session management,
    retry logic, and structured error handling.

    Usage:
        fmg = FortiManagerAPI(host="10.0.0.1", username="admin", password="pass", adom="root")
        fmg.login()
        try:
            result = fmg.get_address_objects()
        finally:
            fmg.logout()
    """

    def __init__(
        self,
        host: str,
        username: str,
        password: str = "",
        api_key: str = "",
        adom: str = "root",
        port: int = 443,
        verify_ssl: bool = False,
        timeout: int = 30,
        max_retries: int = 3,
    ):
        """
        Initialize FortiManager API client.

        Args:
            host: FortiManager IP or hostname.
            username: API username.
            password: API password (use this OR api_key, not both).
            api_key: FortiManager API key (used directly as session token).
            adom: Administrative Domain name.
            port: HTTPS port (default 443).
            verify_ssl: Whether to verify SSL certificates.
            timeout: Request timeout in seconds.
            max_retries: Maximum number of retry attempts for failed requests.
        """
        self.host = host
        self.username = username
        self.password = password
        self.api_key = api_key
        self.adom = adom
        self.port = port
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self.max_retries = max_retries

        self.base_url = f"https://{self.host}:{self.port}/jsonrpc"
        self.session_token: Optional[str] = None
        self._request_id: int = 0

        self.logger = setup_logger("fmg_api")

        # Configure requests session with retry adapter
        self._session = requests.Session()
        retry_strategy = Retry(
            total=max_retries,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["POST"],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self._session.mount("https://", adapter)
        self._session.verify = self.verify_ssl
        self._session.headers.update({"Content-Type": "application/json"})
        if self.api_key:
            self._session.headers.update({"Authorization": f"Bearer {self.api_key}"})


    @property
    def _next_id(self) -> int:
        """Generate sequential request IDs for JSON-RPC."""
        self._request_id += 1
        return self._request_id

    def _build_payload(
        self,
        method: str,
        url: str,
        data: Optional[Dict[str, Any]] = None,
        extra_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Build a JSON-RPC payload for FortiManager.

        Args:
            method: RPC method (get, add, set, update, delete, exec).
            url: FortiManager API URL path.
            data: Optional data payload.
            extra_params: Optional extra parameters to include.

        Returns:
            Complete JSON-RPC payload dictionary.
        """
        params = [{"url": url}]

        if data is not None:
            params[0]["data"] = data

        if extra_params:
            params[0].update(extra_params)

        payload: Dict[str, Any] = {
            "method": method,
            "params": params,
            "id": self._next_id,
        }

        if self.session_token:
            payload["session"] = self.session_token

        return payload

    def _send_request(
        self,
        payload: Dict[str, Any],
        description: str = "API call",
    ) -> Dict[str, Any]:
        """
        Send a JSON-RPC request to FortiManager with retry logic.

        Args:
            payload: The JSON-RPC payload.
            description: Human-readable description for logging.

        Returns:
            The API response data.

        Raises:
            FortiManagerAPIError: On API failure or non-zero status.
        """
        self.logger.debug(f"Request [{description}]: {json.dumps(payload, indent=2)}")

        last_error: Optional[Exception] = None

        for attempt in range(1, self.max_retries + 1):
            try:
                response = self._session.post(
                    self.base_url,
                    json=payload,
                    timeout=self.timeout,
                )
                response.raise_for_status()
                result = response.json()

                self.logger.debug(f"Response [{description}]: {json.dumps(result, indent=2)}")

                # Check for RPC-level errors
                if "result" in result:
                    status = result["result"][0].get("status", {})
                    code = status.get("code", -1)
                    message = status.get("message", "Unknown error")

                    if code != 0:
                        raise FortiManagerAPIError(
                            message=f"{description} failed: {message}",
                            status_code=code,
                            url=payload.get("params", [{}])[0].get("url", ""),
                        )

                    self.logger.info(f"✓ {description} — status: {message}")
                    return result["result"][0]

                return result

            except requests.exceptions.ConnectionError as e:
                last_error = e
                self.logger.warning(
                    f"Connection error on attempt {attempt}/{self.max_retries} "
                    f"for [{description}]: {e}"
                )
                if attempt < self.max_retries:
                    wait = 2 ** attempt
                    self.logger.info(f"Retrying in {wait}s...")
                    time.sleep(wait)

            except requests.exceptions.Timeout as e:
                last_error = e
                self.logger.warning(
                    f"Timeout on attempt {attempt}/{self.max_retries} "
                    f"for [{description}]: {e}"
                )
                if attempt < self.max_retries:
                    wait = 2 ** attempt
                    self.logger.info(f"Retrying in {wait}s...")
                    time.sleep(wait)

            except FortiManagerAPIError:
                raise  # Don't retry on API-level errors

            except requests.exceptions.RequestException as e:
                last_error = e
                self.logger.error(f"Request failed [{description}]: {e}")
                raise FortiManagerAPIError(
                    message=str(e),
                    url=payload.get("params", [{}])[0].get("url", ""),
                )

        raise FortiManagerAPIError(
            message=f"All {self.max_retries} retries exhausted for [{description}]: {last_error}",
            url=payload.get("params", [{}])[0].get("url", ""),
        )

    # ── Session Management ───────────────────────────────────────────

    def login(self) -> None:
        """
        Authenticate with FortiManager and obtain a session token.

        Supports two authentication methods:
          1. API Key — used directly as session token (no login call needed)
          2. Username/Password — calls /sys/login/user to get a session

        Raises:
            FortiManagerAPIError: If authentication fails.
        """
        self.logger.info(f"Authenticating to FortiManager at {self.host}...")

        # Method 1: API Key — use directly via HTTP Bearer token
        if self.api_key:
            self.logger.info(f"✓ Authenticated via API key to ADOM '{self.adom}'")
            return

        # Method 2: Username/Password
        if not self.password:
            raise FortiManagerAPIError(
                message="No password or api_key provided. Set one in config.yaml.",
                url="/sys/login/user",
            )

        payload = {
            "method": "exec",
            "params": [
                {
                    "url": "/sys/login/user",
                    "data": {
                        "user": self.username,
                        "passwd": self.password,
                    },
                }
            ],
            "id": self._next_id,
        }

        try:
            response = self._session.post(
                self.base_url,
                json=payload,
                timeout=self.timeout,
            )
            response.raise_for_status()
            result = response.json()

            session = result.get("session")
            if not session:
                status = result.get("result", [{}])[0].get("status", {})
                raise FortiManagerAPIError(
                    message=f"Login failed: {status.get('message', 'No session returned')}",
                    status_code=status.get("code", -1),
                    url="/sys/login/user",
                )

            self.session_token = session
            self.logger.info(f"✓ Authenticated successfully to ADOM '{self.adom}'")

        except requests.exceptions.RequestException as e:
            raise FortiManagerAPIError(
                message=f"Connection to FortiManager failed: {e}",
                url="/sys/login/user",
            )

    def logout(self) -> None:
        """Terminate the FortiManager session."""
        if self.api_key:
            self.logger.info("API Key authentication used — no logout required")
            return

        if not self.session_token:
            self.logger.warning("No active session to logout from")
            return

        try:
            payload = self._build_payload("exec", "/sys/logout")
            self._session.post(self.base_url, json=payload, timeout=self.timeout)
            self.logger.info("✓ Session terminated successfully")
        except Exception as e:
            self.logger.warning(f"Logout cleanup failed (non-critical): {e}")
        finally:
            self.session_token = None

    # ── Address Object Operations ────────────────────────────────────

    def get_address_objects(self) -> List[Dict[str, Any]]:
        """
        Retrieve all firewall address objects from the ADOM.

        Returns:
            List of address object dictionaries.
        """
        url = f"/pm/config/adom/{self.adom}/obj/firewall/address"
        payload = self._build_payload("get", url)
        result = self._send_request(payload, "Get address objects")
        return result.get("data", [])

    def get_address_object_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        """
        Retrieve a specific address object by name.

        Args:
            name: Address object name.

        Returns:
            Address object dictionary or None if not found.
        """
        url = f"/pm/config/adom/{self.adom}/obj/firewall/address/{name}"
        payload = self._build_payload("get", url)

        try:
            result = self._send_request(payload, f"Get address '{name}'")
            return result.get("data", None)
        except FortiManagerAPIError as e:
            if e.status_code == -3:  # Object not found
                return None
            raise

    def create_address_object(self, obj_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new firewall address object in the ADOM.

        Args:
            obj_data: Address object data (name, type, subnet, fqdn, etc.)

        Returns:
            API response data.
        """
        url = f"/pm/config/adom/{self.adom}/obj/firewall/address"
        payload = self._build_payload("add", url, data=obj_data)
        return self._send_request(payload, f"Create address '{obj_data.get('name', 'unknown')}'")

    def update_address_object(self, name: str, obj_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update an existing firewall address object in the ADOM.

        Args:
            name: Original name of the object to update.
            obj_data: Updated address object data.

        Returns:
            API response data.
        """
        url = f"/pm/config/adom/{self.adom}/obj/firewall/address/{name}"
        payload = self._build_payload("set", url, data=obj_data)
        return self._send_request(payload, f"Update address '{name}'")

    def delete_address_object(self, name: str) -> Dict[str, Any]:
        """
        Delete a firewall address object from the ADOM.

        Args:
            name: Address object name.

        Returns:
            API response data.
        """
        url = f"/pm/config/adom/{self.adom}/obj/firewall/address/{name}"
        payload = self._build_payload("delete", url)
        return self._send_request(payload, f"Delete address '{name}'")

    # ── Address Group Operations ─────────────────────────────────────

    def get_address_groups(self) -> List[Dict[str, Any]]:
        """
        Retrieve all firewall address groups from the ADOM.

        Returns:
            List of address group dictionaries.
        """
        url = f"/pm/config/adom/{self.adom}/obj/firewall/addrgrp"
        payload = self._build_payload("get", url)
        result = self._send_request(payload, "Get address groups")
        return result.get("data", [])

    def get_address_group_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        """
        Retrieve a specific address group by name.

        Args:
            name: Address group name.

        Returns:
            Address group dictionary or None if not found.
        """
        url = f"/pm/config/adom/{self.adom}/obj/firewall/addrgrp/{name}"
        payload = self._build_payload("get", url)

        try:
            result = self._send_request(payload, f"Get group '{name}'")
            return result.get("data", None)
        except FortiManagerAPIError as e:
            if e.status_code == -3:
                return None
            raise

    def create_address_group(
        self, name: str, members: List[str], comment: str = ""
    ) -> Dict[str, Any]:
        """
        Create a new firewall address group.

        Args:
            name: Group name.
            members: List of member address object names.
            comment: Optional group comment.

        Returns:
            API response data.
        """
        url = f"/pm/config/adom/{self.adom}/obj/firewall/addrgrp"
        data = {
            "name": name,
            "member": members,
        }
        if comment:
            data["comment"] = comment

        payload = self._build_payload("add", url, data=data)
        return self._send_request(payload, f"Create group '{name}'")

    def update_address_group(
        self, name: str, members: List[str]
    ) -> Dict[str, Any]:
        """
        Update an existing address group's member list.

        Args:
            name: Group name.
            members: Complete updated member list.

        Returns:
            API response data.
        """
        url = f"/pm/config/adom/{self.adom}/obj/firewall/addrgrp/{name}"
        data = {"member": members}
        payload = self._build_payload("update", url, data=data)
        return self._send_request(payload, f"Update group '{name}'")

    # ── Install / Deploy ─────────────────────────────────────────────

    def install_policy_package(
        self,
        package_name: str = "default",
        device_name: Optional[str] = None,
        vdom: str = "root",
    ) -> Dict[str, Any]:
        """
        Trigger a policy package install to push config to FortiGates.

        Args:
            package_name: Policy package name.
            device_name: Specific device to install to (optional).
            vdom: VDOM name.

        Returns:
            API response with task ID.
        """
        url = "/securityconsole/install/package"

        scope = []
        if device_name:
            scope.append({"name": device_name, "vdom": vdom})

        data: Dict[str, Any] = {
            "adom": self.adom,
            "pkg": package_name,
        }
        if scope:
            data["scope"] = scope

        payload = self._build_payload("exec", url, data=data)
        return self._send_request(payload, f"Install package '{package_name}'")

    def get_task_status(self, task_id: int) -> Dict[str, Any]:
        """
        Check the status of an async FortiManager task.

        Args:
            task_id: Task ID from a previous operation.

        Returns:
            Task status dictionary.
        """
        url = f"/task/task/{task_id}"
        payload = self._build_payload("get", url)
        return self._send_request(payload, f"Get task {task_id} status")

    def wait_for_task(
        self, task_id: int, poll_interval: int = 5, max_wait: int = 300
    ) -> Dict[str, Any]:
        """
        Poll a task until completion or timeout.

        Args:
            task_id: Task ID to monitor.
            poll_interval: Seconds between polls.
            max_wait: Maximum seconds to wait.

        Returns:
            Final task status.

        Raises:
            FortiManagerAPIError: If task times out or fails.
        """
        self.logger.info(f"Waiting for task {task_id} to complete (timeout: {max_wait}s)...")
        elapsed = 0

        while elapsed < max_wait:
            result = self.get_task_status(task_id)
            data = result.get("data", {})
            percent = data.get("percent", 0)
            state = data.get("state", "unknown")

            self.logger.info(f"Task {task_id}: {percent}% — state: {state}")

            if percent == 100 or state in ("done", "error", "cancelled"):
                if state == "error":
                    line = data.get("line", [])
                    detail = line[0].get("detail", "No detail") if line else "No detail"
                    raise FortiManagerAPIError(
                        message=f"Task {task_id} failed: {detail}",
                        status_code=-1,
                        url=f"/task/task/{task_id}",
                    )
                return result

            time.sleep(poll_interval)
            elapsed += poll_interval

        raise FortiManagerAPIError(
            message=f"Task {task_id} timed out after {max_wait}s",
            url=f"/task/task/{task_id}",
        )
