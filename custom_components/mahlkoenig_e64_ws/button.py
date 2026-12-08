"""Button platform for Mahlkönig E64 WS actions."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity
from .local_wss import LocalWssError

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[MahlkoenigE64WsCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Mahlkönig E64 WS button entities."""
    coordinator = entry.runtime_data
    entities: list[ButtonEntity] = [ForceRefreshButton(coordinator)]
    if coordinator.gbs_enabled:
        entities.extend(
            [
                GbsArmShotButton(coordinator),
                GbsAbortShotButton(coordinator),
            ]
        )
    if coordinator.cloud_enabled:
        entities.append(MarkNotificationsReadButton(coordinator))
    if coordinator.local_wss_enabled:
        entities.extend(
            [
                RebootGrinderButton(coordinator),
                ResetEspButton(coordinator),
            ]
        )
        if coordinator.local_dev_control_enabled:
            entities.extend(
                [
                    DevStopAgsaButton(coordinator),
                    DevTareScaleButton(coordinator),
                ]
            )
    async_add_entities(entities)


class ForceRefreshButton(MahlkoenigE64WsEntity, ButtonEntity):
    """Trigger an immediate Sync Cloud & Local WSS/DB refresh."""

    _attr_translation_key = "force_refresh"
    _attr_icon = "mdi:refresh"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "button_force_refresh")

    async def async_press(self) -> None:
        await self.coordinator.async_force_refresh(include_slow=True)


class GbsArmShotButton(MahlkoenigE64WsEntity, ButtonEntity):
    """Manually arm the local GbS state machine into ACTIVE SERVING."""

    _attr_translation_key = "gbs_arm_shot"
    _attr_icon = "mdi:play-circle-outline"

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "button_gbs_arm_shot")

    async def async_press(self) -> None:
        self.coordinator.arm_gbs_shot()


class GbsAbortShotButton(MahlkoenigE64WsEntity, ButtonEntity):
    """Abort the currently running GbS shot so the grinder skips burr adjustment."""

    _attr_translation_key = "gbs_abort_shot"
    _attr_icon = "mdi:stop-circle-outline"

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "button_gbs_abort_shot")

    async def async_press(self) -> None:
        self.coordinator.abort_gbs_shot(source="button_abort")


class MarkNotificationsReadButton(MahlkoenigE64WsEntity, ButtonEntity):
    """Mark all unread Mahlkönig Sync Cloud notifications as read."""

    _attr_translation_key = "mark_notifications_read"
    _attr_icon = "mdi:bell-check-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "button_mark_notifications_read")

    async def async_press(self) -> None:
        if not self.coordinator.sync_api or not self.coordinator.data:
            return
        ids = [
            int(n["notificationId"])
            for n in self.coordinator.data.notifications
            if isinstance(n.get("notificationId"), int)
        ]
        if ids:
            await self.coordinator.sync_api.async_mark_notifications_read(ids)
            await self.coordinator.async_force_refresh(include_slow=False)


class RebootGrinderButton(MahlkoenigE64WsEntity, ButtonEntity):
    """Reboot the Mahlkönig E64 WS locally via POST /rest_api/reboot (stock firmware)."""

    _attr_translation_key = "reboot"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "button_reboot")

    async def async_press(self) -> None:
        if not self.coordinator.local_wss:
            raise HomeAssistantError("Local On-Grinder HTTPS/WSS is not enabled")
        try:
            await self.coordinator.local_wss.async_reboot()
        except LocalWssError as err:
            raise HomeAssistantError(f"Could not reboot E64 WS: {err}") from err


class ResetEspButton(MahlkoenigE64WsEntity, ButtonEntity):
    """Reset the grinder's ESP Wi-Fi co-processor via stock WSS GrinderAction/EspReset."""

    _attr_translation_key = "reset_esp"
    _attr_icon = "mdi:wifi-refresh"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "button_reset_esp")

    async def async_press(self) -> None:
        if not self.coordinator.local_wss:
            raise HomeAssistantError("Local On-Grinder HTTPS/WSS is not enabled")
        try:
            await self.coordinator.local_wss.async_reset_esp()
        except LocalWssError as err:
            raise HomeAssistantError(f"Could not reset E64 WS ESP co-processor: {err}") from err


class DevStopAgsaButton(MahlkoenigE64WsEntity, ButtonEntity):
    """Emergency-stop the burr adjustment motor (opt-in development RootFS only)."""

    _attr_translation_key = "dev_stop_agsa"
    _attr_icon = "mdi:hand-back-right-outline"

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "button_dev_stop_agsa")

    async def async_press(self) -> None:
        if not self.coordinator.local_wss:
            raise HomeAssistantError("Local On-Grinder WSS is not enabled")
        try:
            await self.coordinator.local_wss.async_send_dev_grinder_action("StopAgsa")
        except (LocalWssError, ValueError) as err:
            raise HomeAssistantError(f"StopAgsa failed: {err}") from err


class DevTareScaleButton(MahlkoenigE64WsEntity, ButtonEntity):
    """Tare the integrated load cell (opt-in development RootFS only)."""

    _attr_translation_key = "dev_tare_scale"
    _attr_icon = "mdi:scale-balance"

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "button_dev_tare_scale")

    async def async_press(self) -> None:
        if not self.coordinator.local_wss:
            raise HomeAssistantError("Local On-Grinder WSS is not enabled")
        try:
            await self.coordinator.local_wss.async_send_dev_grinder_action("StartTara")
        except (LocalWssError, ValueError) as err:
            raise HomeAssistantError(f"StartTara failed: {err}") from err
