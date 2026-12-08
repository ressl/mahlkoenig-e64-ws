"""Button platform for Mahlkönig E64 WS actions."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity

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
    async_add_entities(entities)


class ForceRefreshButton(MahlkoenigE64WsEntity, ButtonEntity):
    """Trigger an immediate Sync Cloud & Local WSS refresh."""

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
