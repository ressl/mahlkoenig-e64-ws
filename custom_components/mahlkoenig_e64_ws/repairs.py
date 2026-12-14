"""Home Assistant Repairs for the grinder address and TLS certificate."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.repairs import RepairsFlow
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import issue_registry as ir
import voluptuous as vol

from .const import (
    CONF_ENABLE_GBS,
    CONF_ENABLE_LOCAL_WSS,
    CONF_LOCAL_CERTIFICATE,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_ROLE,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_PORT,
    DOMAIN,
    LOCAL_DEFAULT_ROLE,
    LOCAL_WSS_DEFAULT_PORT,
)
from .local_host import sanitize_local_host
from .local_session import local_flow_session
from .local_wss import (
    E64WsLocalWssClient,
    LocalWssAuthError,
    LocalWssCertificateError,
    LocalWssError,
)
from .tls import (
    E64CertificateError,
    FetchedCertificate,
    async_fetch_grinder_certificates,
    bundle_fingerprints,
    create_ssl_context,
    format_certificate_list,
    join_pem_bundle,
    validate_certificate,
)

_LOGGER = logging.getLogger(__name__)


class GbsHostRepairFlow(RepairsFlow):
    """Collect the grinder address missing from older Grind-by-Sync entries."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Check the current entry again on submit in case it changed while the form was open."""
        entry_id = str((self.data or {}).get("entry_id") or "")
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if (
            not entry
            or entry.domain != DOMAIN
            or not entry.options.get(CONF_ENABLE_GBS, entry.data.get(CONF_ENABLE_GBS))
            or sanitize_local_host(str(entry.data.get(CONF_LOCAL_HOST) or ""))
        ):
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="no_longer_needed")

        errors: dict[str, str] = {}
        if user_input is not None and CONF_LOCAL_HOST in user_input:
            if host := sanitize_local_host(user_input[CONF_LOCAL_HOST]):
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_LOCAL_HOST: host}
                )
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_create_entry(title="", data={})
            errors[CONF_LOCAL_HOST] = "invalid_host"
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({vol.Required(CONF_LOCAL_HOST): str}),
            description_placeholders={"name": entry.title},
            errors=errors,
        )


class E64WsCertificateRepairFlow(RepairsFlow):
    """Inline TOFU Repairs flow displaying every live grinder certificate before pinning."""

    def __init__(self) -> None:
        super().__init__()
        self._entry: ConfigEntry | None = None
        self._fetched: list[FetchedCertificate] | None = None
        self._old_fingerprints: set[str] = set()

    def _resolve_entry(self) -> ConfigEntry | None:
        entry_id = str((self.data or {}).get("entry_id") or "").strip()
        if not entry_id:
            for prefix in ("local_wss_certificate_mismatch_", "local_wss_tls_unpinned_"):
                if self.issue_id.startswith(prefix):
                    entry_id = self.issue_id.removeprefix(prefix)
                    break
        if not entry_id:
            return None
        return self.hass.config_entries.async_get_entry(entry_id)

    async def _async_inspect_live_certs(self, host: str, wss_port: int) -> tuple[str | None, str]:
        """Fetch and validate every live grinder certificate without sending credentials."""
        try:
            fetched = await async_fetch_grinder_certificates(host, wss_port)
        except (OSError, TimeoutError, ValueError) as err:
            _LOGGER.warning("E64 WS repair flow could not reach %s: %s", host, err)
            return "cannot_connect_local", str(err)[:220]
        except E64CertificateError as err:
            return "invalid_certificate", str(err)[:220]

        try:
            for item in fetched:
                validate_certificate(item.info)
        except E64CertificateError as err:
            return "invalid_certificate", str(err)[:220]

        self._fetched = fetched
        return None, ""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Locate the entry and enter inline certificate confirmation."""
        self._entry = self._resolve_entry()
        if (
            self._entry is None
            or not self._entry.data.get(CONF_ENABLE_LOCAL_WSS)
            or not self._entry.data.get(CONF_LOCAL_HOST)
        ):
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="entry_not_found")

        old_pin = str(self._entry.data.get(CONF_LOCAL_CERTIFICATE) or "").strip()
        self._old_fingerprints = bundle_fingerprints(old_pin)
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show every fetched certificate fingerprint and pin only after explicit confirmation."""
        if self._entry is None:
            return self.async_abort(reason="entry_not_found")

        host = str(self._entry.data.get(CONF_LOCAL_HOST) or "").strip()
        wss_port = int(self._entry.data.get(CONF_LOCAL_WSS_PORT, LOCAL_WSS_DEFAULT_PORT))
        role = str(self._entry.data.get(CONF_LOCAL_ROLE, LOCAL_DEFAULT_ROLE))
        password = str(self._entry.data.get(CONF_LOCAL_PASSWORD) or "")
        errors: dict[str, str] = {}
        error_detail = ""

        just_fetched = False
        if not self._fetched:
            err_key, error_detail = await self._async_inspect_live_certs(host, wss_port)
            if err_key is not None:
                errors["base"] = err_key
            else:
                just_fetched = True

        if (
            user_input is not None
            and not just_fetched
            and not errors
            and self._fetched
        ):
            pem_bundle = join_pem_bundle(self._fetched)
            try:
                ssl_ctx = await self.hass.async_add_executor_job(
                    create_ssl_context, pem_bundle
                )
                with local_flow_session(self.hass) as session:
                    client = E64WsLocalWssClient(
                        session,
                        host,
                        password,
                        role=role,
                        wss_port=wss_port,
                        verify_ssl=True,
                        ssl_context=ssl_ctx,
                    )
                    await client.async_fetch_snapshot()
            except LocalWssAuthError as err:
                errors["base"] = "invalid_local_auth"
                error_detail = str(err)[:220]
            except LocalWssCertificateError as err:
                self._fetched = None
                errors["base"] = "invalid_certificate"
                error_detail = str(err)[:220]
            except LocalWssError as err:
                errors["base"] = "cannot_connect_local"
                error_detail = str(err)[:220]
            else:
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    data={
                        **self._entry.data,
                        CONF_LOCAL_CERTIFICATE: pem_bundle,
                        CONF_LOCAL_VERIFY_SSL: True,
                    },
                )
                ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
                ir.async_delete_issue(
                    self.hass, DOMAIN, f"local_wss_certificate_mismatch_{self._entry.entry_id}"
                )
                ir.async_delete_issue(
                    self.hass, DOMAIN, f"local_wss_tls_unpinned_{self._entry.entry_id}"
                )
                for flow in self.hass.config_entries.flow.async_progress_by_handler(DOMAIN):
                    ctx = flow.get("context") or {}
                    if (
                        ctx.get("source") == SOURCE_REAUTH
                        and ctx.get("entry_id") == self._entry.entry_id
                        and ctx.get("mk_tls_reauth") is True
                    ):
                        self.hass.config_entries.flow.async_abort(flow["flow_id"])
                self.hass.config_entries.async_schedule_reload(self._entry.entry_id)
                return self.async_create_entry(title="", data={})

        old_fp_str = ", ".join(sorted(self._old_fingerprints)) if self._old_fingerprints else "—"
        cert_details = format_certificate_list(self._fetched or [], self._old_fingerprints)
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={
                "name": self._entry.title,
                "host": host,
                "old_fingerprint": old_fp_str,
                "cert_details": cert_details,
                "error_detail": error_detail,
            },
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the fix flow for the reported issue."""
    if issue_id.startswith("gbs_host_required_"):
        return GbsHostRepairFlow()
    return E64WsCertificateRepairFlow()
