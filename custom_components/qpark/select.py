"""Selectors for the plate and the payment method the Start parking button uses."""

from collections.abc import Callable

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .coordinator import QParkConfigEntry, QParkCoordinator
from .entity import QParkEntity

PARALLEL_UPDATES = 0

AUTOMATIC = "Automatic"  # the saved or last-session value; a dynamic list cannot be translated


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QParkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the selectors."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            QParkChoiceSelect(
                coordinator,
                key="license_plate",
                attribute="typed_plate",
                choices=lambda: {plate.label: plate.value for plate in coordinator.plates},
                in_use=lambda: coordinator.start_defaults()[0],
            ),
            QParkChoiceSelect(
                coordinator,
                key="payment_method",
                attribute="typed_payment",
                choices=lambda: {setup.label: setup.id for setup in coordinator.payment_setups},
                in_use=lambda: coordinator.start_defaults()[2],
            ),
        ]
    )


class QParkChoiceSelect(QParkEntity, SelectEntity, RestoreEntity):
    """Chooses one of the account's plates or payment methods; Automatic uses the saved or last-session one."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: QParkCoordinator,
        *,
        key: str,
        attribute: str,
        choices: Callable[[], dict[str, str]],
        in_use: Callable[[], str | None],
    ) -> None:
        """Initialise the selector."""
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._attribute = attribute
        self._choices = choices
        self._in_use = in_use

    @property
    def options(self) -> list[str]:
        """Return Automatic and the labels of what the account has."""
        return [AUTOMATIC, *self._choices()]

    @property
    def current_option(self) -> str | None:
        """Return the chosen label, Automatic when nothing is chosen, or None when the choice is gone."""
        chosen = getattr(self.coordinator, self._attribute)
        if not chosen:
            return AUTOMATIC
        return next((label for label, value in self._choices().items() if value == chosen), None)

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Show the plate or payment method id the Start parking button will use."""
        return {"in_use": self._in_use()}

    async def async_added_to_hass(self) -> None:
        """Bring back the choice from before a restart, when it is still on offer."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and (value := self._choices().get(last.state)):
            setattr(self.coordinator, self._attribute, value)

    async def async_select_option(self, option: str) -> None:
        """Save the choice and let the Start parking button notice."""
        setattr(self.coordinator, self._attribute, self._choices().get(option, ""))
        self.coordinator.async_update_listeners()
