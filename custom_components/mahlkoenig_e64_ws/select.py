"""Select platform for Mahlkönig E64 WS recipes (Cloud & Local) and GbS machine status."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .analytics import mg_to_g, ms_to_s
from .coordinator import MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity
from .gbs_server import MachineStatus

PARALLEL_UPDATES = 1

_GBS_STATUS_OPTIONS = ["on", "off", "eco", "testing", "fault"]
_GBS_STATUS_MAP: dict[str, MachineStatus] = {
    "on": MachineStatus.ON,
    "off": MachineStatus.OFF,
    "eco": MachineStatus.ECO,
    "testing": MachineStatus.TESTING,
    "fault": MachineStatus.FAULT,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[MahlkoenigE64WsCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Mahlkönig E64 WS select entities for enabled paths."""
    coordinator = entry.runtime_data
    entities: list[SelectEntity] = []
    if coordinator.cloud_enabled:
        entities.append(CloudRecipeSelect(coordinator))
    if coordinator.local_wss_enabled:
        entities.append(LocalRecipeSelect(coordinator))
    if coordinator.gbs_enabled:
        entities.append(GbsMachineStatusSelect(coordinator))
    if entities:
        async_add_entities(entities)


class CloudRecipeSelect(MahlkoenigE64WsEntity, SelectEntity):
    """Select an existing Mahlkönig Sync Cloud recipe for inspection or slot assignment."""

    _attr_translation_key = "cloud_recipe"
    _attr_icon = "mdi:book-open-page-variant"

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "select_cloud_recipe")

    def _recipe_label(self, recipe: dict[str, Any]) -> str:
        rid = recipe.get("cloudRecipeId")
        name = str(recipe.get("name") or f"Recipe #{rid}").strip()
        bean = str(recipe.get("bean") or "").strip()
        return f"{name} ({bean}) [#{rid}]" if bean else f"{name} [#{rid}]"

    @property
    def options(self) -> list[str]:
        if not self.coordinator.data or not self.coordinator.data.cloud_recipes:
            return ["(none)"]
        return [self._recipe_label(r) for r in self.coordinator.data.cloud_recipes]

    @property
    def current_option(self) -> str | None:
        if not self.coordinator.data or not self.coordinator.data.cloud_recipes:
            return "(none)"
        selected_id = self.coordinator.selected_cloud_recipe_id
        for r in self.coordinator.data.cloud_recipes:
            if r.get("cloudRecipeId") == selected_id:
                return self._recipe_label(r)
        return self._recipe_label(self.coordinator.data.cloud_recipes[0])

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.coordinator.data or not self.coordinator.data.cloud_recipes:
            return None
        selected_id = self.coordinator.selected_cloud_recipe_id
        for r in self.coordinator.data.cloud_recipes:
            if r.get("cloudRecipeId") == selected_id:
                return {
                    "cloud_recipe_id": r.get("cloudRecipeId"),
                    "name": r.get("name"),
                    "bean": r.get("bean"),
                    "mode": r.get("mode"),
                    "type": r.get("type"),
                    "grind_weight_g": mg_to_g(r.get("grindWeight"), 1),
                    "grind_time_s": ms_to_s(r.get("grindTime"), 1),
                    "coarseness_um": r.get("coarseness"),
                    "brew_weight_g": mg_to_g(r.get("brewWeight"), 1),
                    "brew_time_s": ms_to_s(r.get("brewTime"), 1),
                    "brew_temperature_c": r.get("brewTemperature"),
                    "brew_ratio": r.get("brewRatio"),
                    "status": r.get("status"),
                }
        return None

    async def async_select_option(self, option: str) -> None:
        if not self.coordinator.data:
            return
        for r in self.coordinator.data.cloud_recipes:
            if self._recipe_label(r) == option and isinstance(r.get("cloudRecipeId"), int):
                self.coordinator.set_selected_cloud_recipe_id(r["cloudRecipeId"])
                return


class LocalRecipeSelect(MahlkoenigE64WsEntity, SelectEntity):
    """Browse local on-grinder E64 WS recipe slots (read directly from local SQLite DB)."""

    _attr_translation_key = "local_recipe"
    _attr_icon = "mdi:coffee-maker-check-outline"

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "select_local_recipe")

    def _slot_label(self, rec: dict[str, Any]) -> str:
        slot = rec.get("slot")
        rtype = str(rec.get("type") or "Recipe")
        mode = str(rec.get("mode") or "")
        if rec.get("dose_target_g") is not None:
            target = f"{rec['dose_target_g']}g"
        elif rec.get("grind_time_target_s") is not None:
            target = f"{rec['grind_time_target_s']}s"
        else:
            target = mode or "Manual"
        suffix = "" if rec.get("active") else " (off)"
        return f"Slot {slot}: {rtype} ({target}){suffix}"

    @property
    def options(self) -> list[str]:
        db = self.coordinator.data.local_db if self.coordinator.data else None
        if not db or not db.recipes:
            return ["(none)"]
        return [self._slot_label(r) for r in db.recipes]

    @property
    def current_option(self) -> str | None:
        db = self.coordinator.data.local_db if self.coordinator.data else None
        if not db or not db.recipes:
            return "(none)"
        sel_slot = self.coordinator.selected_local_recipe_slot
        for r in db.recipes:
            if r.get("slot") == sel_slot:
                return self._slot_label(r)
        return self._slot_label(db.recipes[0])

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        db = self.coordinator.data.local_db if self.coordinator.data else None
        if not db or not db.recipes:
            return None
        sel_slot = self.coordinator.selected_local_recipe_slot
        for r in db.recipes:
            if r.get("slot") == sel_slot:
                return {
                    "slot": r.get("slot"),
                    "active": r.get("active"),
                    "selected_on_grinder": r.get("selected"),
                    "mode": r.get("mode"),
                    "type": r.get("type"),
                    "icon": r.get("icon"),
                    "dose_target_g": r.get("dose_target_g"),
                    "grind_time_target_s": r.get("grind_time_target_s"),
                    "coarseness_um": r.get("coarseness_um"),
                    "brew_time_target_s": r.get("brew_time_target_s"),
                    "brew_weight_target_g": r.get("brew_weight_target_g"),
                    "cloud_recipe_id": r.get("cloud_recipe_id"),
                    "gbs_target_um": r.get("gbs_target_um"),
                    "gbs_init_um": r.get("gbs_init_um"),
                    "gbs_mode": r.get("gbs_mode"),
                }
        return None

    async def async_select_option(self, option: str) -> None:
        db = self.coordinator.data.local_db if self.coordinator.data else None
        if not db:
            return
        for r in db.recipes:
            if self._slot_label(r) == option and isinstance(r.get("slot"), int):
                self.coordinator.set_selected_local_recipe_slot(r["slot"])
                return


class GbsMachineStatusSelect(MahlkoenigE64WsEntity, SelectEntity, RestoreEntity):
    """Select the emulated Xenia espresso machine base status mirrored to the E64 WS."""

    _attr_translation_key = "gbs_machine_status"
    _attr_icon = "mdi:state-machine"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = _GBS_STATUS_OPTIONS

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "select_gbs_machine_status")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state in _GBS_STATUS_MAP:
            self.coordinator.gbs_machine.base_status = _GBS_STATUS_MAP[last.state]
            self.coordinator._sync_gbs_into_data()

    @property
    def current_option(self) -> str:
        name = self.coordinator.gbs_machine.base_status.name.lower()
        return name if name in _GBS_STATUS_MAP else "on"

    async def async_select_option(self, option: str) -> None:
        if option in _GBS_STATUS_MAP:
            self.coordinator.gbs_machine.base_status = _GBS_STATUS_MAP[option]
            self.coordinator._sync_gbs_into_data()
