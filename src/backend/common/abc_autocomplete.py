"""Autocomplete entities from the A-team through the ABC (SCRUM-7039).

The form's autocompletes used to come from the caltech-curation CGI datatype_objects.cgi. Genes, variations, strains,
transgenes, species and diseases now come from the ABC endpoint /ontology/search_entity, which searches the A-team
database. Persons stay on the CGI: the A-team has no WB persons.

The endpoint's JSON is turned into the CGI's text lines, which is what the form parses: one "name ( ID ) " line per
entity (plus " [matched name]" when a synonym matched) and a final "more ..." line when there are more matches.
"""
import logging
import re
import urllib.parse
from typing import Dict, Iterable, List, NamedTuple, Optional

import requests
from wbtools.literature.paper import ABC_API, ABCRequestError
from wbtools.utils.auth_utils import generate_headers, get_authentication_token

logger = logging.getLogger(__name__)

AUTOCOMPLETE_LIMIT = 20
AUTOCOMPLETE_TIMEOUT = 30
ELEGANS_TAXON = "NCBITaxon:6239"
NCBI_TAXON_PREFIX = "NCBITaxon:"
MORE_LINE = "more ..."


class Search(NamedTuple):
    entity_type: str  # the ABC endpoint's entity type
    curie_prefix: Optional[str]
    taxon: Optional[str]


# the CGI objectType of each autocomplete the ABC serves
SEARCHES: Dict[str, Search] = {
    "gene": Search("gene", "WB:WBGene", ELEGANS_TAXON),
    "variation": Search("allele", "WB:WBVar", ELEGANS_TAXON),
    "transgene": Search("allele", "WB:WBTransgene", ELEGANS_TAXON),
    "strain": Search("agm", "WB:WBStrain", ELEGANS_TAXON),
    "species": Search("species", NCBI_TAXON_PREFIX, None),
    "humandoid": Search("disease", "DOID:", None),
}
# a WB id typed as the form shows it (WBGene00000897), to look up as its curie
WB_ID = re.compile(r"(WB(?:Gene|Var|Transgene|Strain))(\d+)", re.IGNORECASE)
WB_ID_PREFIXES = {prefix.lower(): prefix for prefix in ("WBGene", "WBVar", "WBTransgene", "WBStrain")}


def search_abc(entity_type: str, query: str, curie_prefix: Optional[str] = None, taxon: Optional[str] = None,
               limit: int = AUTOCOMPLETE_LIMIT) -> dict:
    """the ABC's {"results": [...], "more": bool} for one search

    Raises:
        ABCRequestError: if the ABC can't be read
    """
    path = f"/ontology/search_entity/{entity_type}/{urllib.parse.quote(query, safe='')}"
    params = {"limit": limit}
    if curie_prefix:
        params["curie_prefix"] = curie_prefix
    if taxon:
        params["taxon"] = taxon
    try:
        response = requests.get(f"https://{ABC_API}{path}", params=params,
                                headers=generate_headers(get_authentication_token()), timeout=AUTOCOMPLETE_TIMEOUT)
    except requests.exceptions.RequestException as e:
        raise ABCRequestError(f"ABC {path} failed: {e}") from e
    if response.status_code != 200:
        raise ABCRequestError(f"ABC {path} failed: HTTP {response.status_code} {response.text[:200]}")
    return response.json()


def _form_id(object_type: str, curie: str) -> str:
    """the id the form shows: WBGene00000897 for WB:WBGene00000897, 54126 for NCBITaxon:54126, DOIDs as they are"""
    if curie.startswith("WB:"):
        return curie[len("WB:"):]
    if object_type == "species" and curie.startswith(NCBI_TAXON_PREFIX):
        return curie[len(NCBI_TAXON_PREFIX):]
    return curie


def _query(object_type: str, user_value: str) -> str:
    """the ABC query of what the author typed: a WB id or a taxon id becomes its curie"""
    value = user_value.strip()
    wb_id = WB_ID.fullmatch(value)
    if wb_id:
        return f"WB:{WB_ID_PREFIXES[wb_id.group(1).lower()]}{wb_id.group(2)}"
    if object_type == "species" and value.isdigit():
        return NCBI_TAXON_PREFIX + value
    return value


def autocomplete_lines(object_type: str, user_value: str) -> str:
    """the CGI text of an autocomplete: "name ( ID ) " lines, then "more ..." when there are more matches

    Raises:
        ValueError: if the ABC does not serve this object type
        ABCRequestError: if the ABC can't be read
    """
    search = SEARCHES.get(object_type)
    if search is None:
        raise ValueError(f"no ABC autocomplete for {object_type}")
    found = search_abc(search.entity_type, _query(object_type, user_value), search.curie_prefix, search.taxon)
    lines = []
    for result in found.get("results", []):
        line = f"{result['name']} ( {_form_id(object_type, result['curie'])} ) "
        matched = result.get("matched")
        if matched and matched != result["name"]:
            line += f"[{matched}]"
        lines.append(line)
    if found.get("more"):
        lines.append(MORE_LINE)
    return "\n".join(lines) + "\n"


def species_taxa(names: Iterable[str]) -> Dict[str, str]:
    """the NCBITaxon curie of each species name the A-team has, by exact name; names it lacks are left out

    The form saves species names to Caltech, and the A-team names many taxa WormBase's species list does not, so the
    ABC sync looks those up here.

    Raises:
        ABCRequestError: if the ABC can't be read
    """
    taxa: Dict[str, str] = {}
    for name in sorted(set(names)):
        found = search_abc("species", name, NCBI_TAXON_PREFIX)
        exact: List[str] = [r["curie"] for r in found.get("results", []) if r.get("name") == name]
        if exact:
            taxa[name] = exact[0]
    return taxa
