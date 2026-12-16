# ruff: noqa: F405
#####################################
#
#   V2 API setup using Django Rest
#
#####################################

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.urls import URLPattern, URLResolver, include, path, re_path
from rest_framework import routers
from rest_framework.reverse import reverse as drf_reverse
from typing_extensions import override

from pokemon_v2.api import *  # noqa: F403

if TYPE_CHECKING:
    from rest_framework.request import Request
    from rest_framework.response import Response


class PokeAPIRootView(routers.APIRootView):
    @override
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        response = super().get(request, *args, **kwargs)
        response.data["meta"] = drf_reverse("meta", request=request)
        response.data = dict(sorted(response.data.items()))
        return response


class PokeAPIRouter(routers.DefaultRouter):
    APIRootView = PokeAPIRootView


router = PokeAPIRouter()


router.register(r"ability", AbilityResource)
router.register(r"berry", BerryResource)
router.register(r"berry-firmness", BerryFirmnessResource)
router.register(r"berry-flavor", BerryFlavorResource)
router.register(r"characteristic", CharacteristicResource)
router.register(r"contest-type", ContestTypeResource)
router.register(r"contest-effect", ContestEffectResource)
router.register(r"egg-group", EggGroupResource)
router.register(r"encounter-method", EncounterMethodResource)
router.register(r"encounter-condition", EncounterConditionResource)
router.register(r"encounter-condition-value", EncounterConditionValueResource)
router.register(r"evolution-chain", EvolutionChainResource)
router.register(r"evolution-trigger", EvolutionTriggerResource)
router.register(r"evolution-variable", EvolutionVariableResource)
router.register(r"generation", GenerationResource)
router.register(r"gender", GenderResource)
router.register(r"growth-rate", GrowthRateResource)
router.register(r"item", ItemResource)
router.register(r"item-category", ItemCategoryResource)
router.register(r"item-attribute", ItemAttributeResource)
router.register(r"item-fling-effect", ItemFlingEffectResource)
router.register(r"item-pocket", ItemPocketResource)
router.register(r"currency", CurrencyResource)
router.register(r"language", LanguageResource)
router.register(r"location", LocationResource)
router.register(r"location-area", LocationAreaResource)
router.register(r"machine", MachineResource)
router.register(r"move", MoveResource)
router.register(r"move-ailment", MoveMetaAilmentResource)
router.register(r"move-battle-style", MoveBattleStyleResource)
router.register(r"move-category", MoveMetaCategoryResource)
router.register(r"move-damage-class", MoveDamageClassResource)
router.register(r"move-learn-method", MoveLearnMethodResource)
router.register(r"move-target", MoveTargetResource)
router.register(r"nature", NatureResource)
router.register(r"pal-park-area", PalParkAreaResource)
router.register(r"pokedex", PokedexResource)
router.register(r"pokemon", PokemonResource)
router.register(r"pokemon-color", PokemonColorResource)
router.register(r"pokemon-form", PokemonFormResource)
router.register(r"pokemon-habitat", PokemonHabitatResource)
router.register(r"pokemon-shape", PokemonShapeResource)
router.register(r"pokemon-species", PokemonSpeciesResource)
router.register(r"pokeathlon-stat", PokeathlonStatResource)
router.register(r"region", RegionResource)
router.register(r"stat", StatResource)
router.register(r"super-contest-effect", SuperContestEffectResource)
router.register(r"trainer", TrainerResource)
router.register(r"type", TypeResource)
router.register(r"version", VersionResource)
router.register(r"version-group", VersionGroupResource)


###########################
#
#   Gotta Get Em' All
#
###########################

urlpatterns: list[URLPattern | URLResolver] = [
    path("api/v2/meta/", PokeapiMetaView.as_view(), name="meta"),
    path("api/v2/", include(router.urls)),
    re_path(
        r"^api/v2/pokemon/(?P<pokemon_id>\d+)/encounters",
        PokemonEncounterView.as_view(),
        name="pokemon_encounters",
    ),
]
