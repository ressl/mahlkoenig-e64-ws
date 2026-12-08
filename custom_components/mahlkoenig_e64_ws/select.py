"""Select platform for browsing & selecting Mahlkönig Sync Cloud Recipes."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .analytics import mg_to_g, ms_to_s
from .coordinator import MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[MahlkoenigE64WsCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Cloud Recipe selector (when Sync Cloud is enabled)."""
    coordinator = entry.runtime_data
    if not coordinator.cloud_enabled:
        return
    async_add_entities([CloudRecipeSelect(coordinator)])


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
