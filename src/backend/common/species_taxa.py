"""Species in the form by taxon, not by name (SCRUM-7039).

The form holds each species as "<taxon id>;%;<name>" (shown as "name ( taxon id )"), the way it holds genes, so a
save sends the taxon the author picked. Caltech keeps storing species by name (afp_species): the save splits the
taxa off before the Caltech write and gives them to the ABC sync.

A species' taxon comes, in this order, from the form, from the paper's ACKnowledge_form tags in the ABC, and only
then from its name: WormBase's species list (pap_species_index), then an exact name match in the A-team.
"""
import re
from typing import Dict, Iterable, List, Tuple

from wbtools.literature.ack_form.constants import SPECIES_TOPIC

TAXON_PREFIX = "NCBITaxon:"
ID_SEPARATOR = ";%;"
ITEM_SEPARATOR = " | "
# an ACKnowledge_form tag's note: the entity as the author entered it, "<name> ( <curie> )"
NOTE_LINE = re.compile(r"^(.*) \( (\S+) \)$")


def _items(value: str) -> List[str]:
    return [item.strip() for item in (value or "").split(ITEM_SEPARATOR) if item.strip()]


def split_form_species(value: str) -> Tuple[str, Dict[str, str]]:
    """the form's species value as Caltech stores it (names only) and the taxon of each name that came with one

    "54126;%;Pristionchus pacificus | Caenorhabditis elegans" ->
    ("Pristionchus pacificus | Caenorhabditis elegans", {"Pristionchus pacificus": "NCBITaxon:54126"})
    """
    names = []
    taxa: Dict[str, str] = {}
    for item in _items(value):
        taxon_id, separator, name = item.partition(ID_SEPARATOR)
        if not separator:
            names.append(item)
            continue
        name = name.strip() or taxon_id.strip()
        names.append(name)
        if taxon_id.strip():
            taxa[name] = TAXON_PREFIX + taxon_id.strip()
    return ITEM_SEPARATOR.join(names), taxa


def tag_species_taxa(tags: Iterable[dict]) -> Dict[str, str]:
    """the taxon of each species name the paper's positive ACKnowledge_form species tags hold, from their notes"""
    taxa: Dict[str, str] = {}
    for tag in sorted(tags, key=lambda t: t.get("topic_entity_tag_id") or 0):
        if tag.get("topic") != SPECIES_TOPIC or tag.get("negated") or not tag.get("entity"):
            continue
        for line in (tag.get("note") or "").split("\n"):
            match = NOTE_LINE.match(line.strip())
            if match and match.group(2) == tag["entity"]:
                taxa.setdefault(match.group(1), tag["entity"])
    return taxa


def with_taxon_ids(value: str, taxa: Dict[str, str]) -> str:
    """a names-only species value in the form's format: each name with a known taxon becomes "<taxon id>;%;<name>",
    a bare taxon curie (a tag without a note) "<taxon id>;%;<curie>"; items that already have an id are kept"""
    if not value:
        return value
    items = []
    for item in _items(value):
        if ID_SEPARATOR in item:
            items.append(item)
        elif item.startswith(TAXON_PREFIX):
            items.append(f"{item[len(TAXON_PREFIX):]}{ID_SEPARATOR}{item}")
        elif item in taxa and taxa[item].startswith(TAXON_PREFIX):
            items.append(f"{taxa[item][len(TAXON_PREFIX):]}{ID_SEPARATOR}{item}")
        else:
            items.append(item)
    return ITEM_SEPARATOR.join(items)


def names_without_ids(value: str) -> List[str]:
    """the names of a species value that have no taxon id yet"""
    return [item for item in _items(value) if ID_SEPARATOR not in item and not item.startswith(TAXON_PREFIX)]
