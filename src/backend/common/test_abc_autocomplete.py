from unittest import mock

import pytest
from wbtools.literature.ack_form.caltech import CaltechData, Row
from wbtools.literature.paper import ABCRequestError

from src.backend.api.endpoints import ack_form_abc
from src.backend.common import abc_autocomplete
from src.backend.common.abc_autocomplete import autocomplete_lines, species_taxa


def result(curie, name, matched=None):
    return {"curie": curie, "name": name, "symbol": name, "matched": matched or name, "taxon": None}


@pytest.fixture
def abc():
    with mock.patch.object(abc_autocomplete, "search_abc") as search:
        search.return_value = {"results": [], "more": False}
        yield search


def test_gene_lines_keep_the_cgi_format(abc):
    abc.return_value = {"results": [result("WB:WBGene00000897", "daf-1"),
                                    result("WB:WBGene00146715", "Cbn-daf-16.1", "Cbn-daf-16")], "more": True}
    assert autocomplete_lines("gene", "daf-1") == \
        "daf-1 ( WBGene00000897 ) \nCbn-daf-16.1 ( WBGene00146715 ) [Cbn-daf-16]\nmore ...\n"
    abc.assert_called_once_with("gene", "daf-1", "WB:WBGene", "NCBITaxon:6239")


@pytest.mark.parametrize("object_type,expected", [
    ("variation", ("allele", "WB:WBVar", "NCBITaxon:6239")),
    ("transgene", ("allele", "WB:WBTransgene", "NCBITaxon:6239")),
    ("strain", ("agm", "WB:WBStrain", "NCBITaxon:6239")),
    ("species", ("species", "NCBITaxon:", None)),
    ("humandoid", ("disease", "DOID:", None)),
])
def test_each_type_searches_its_ateam_entities(abc, object_type, expected):
    autocomplete_lines(object_type, "x")
    entity_type, prefix, taxon = expected
    abc.assert_called_once_with(entity_type, "x", prefix, taxon)


def test_species_lines_show_the_taxon_id(abc):
    abc.return_value = {"results": [result("NCBITaxon:54126", "Pristionchus pacificus")], "more": False}
    assert autocomplete_lines("species", "Pristionchus") == "Pristionchus pacificus ( 54126 ) \n"


def test_disease_lines_keep_the_doid(abc):
    abc.return_value = {"results": [result("DOID:10652", "Alzheimer's disease")], "more": False}
    assert autocomplete_lines("humandoid", "Alzheimer") == "Alzheimer's disease ( DOID:10652 ) \n"


@pytest.mark.parametrize("object_type,typed,query", [
    ("gene", "WBGene00000897", "WB:WBGene00000897"),
    ("gene", "wbgene00000897", "WB:WBGene00000897"),
    ("strain", "WBStrain00000001", "WB:WBStrain00000001"),
    ("species", "54126", "NCBITaxon:54126"),
    ("gene", " daf-1 ", "daf-1"),
])
def test_typed_ids_are_looked_up_as_curies(abc, object_type, typed, query):
    autocomplete_lines(object_type, typed)
    assert abc.call_args.args[1] == query


def test_no_match_is_an_empty_line(abc):
    assert autocomplete_lines("gene", "zzz") == "\n"


def test_person_is_not_an_abc_type():
    with pytest.raises(ValueError):
        autocomplete_lines("person", "Gupta")


def test_species_taxa_takes_exact_names_only(abc):
    abc.side_effect = lambda entity_type, name, prefix: {"results": [
        result("NCBITaxon:2", name + " subsp. x"), result("NCBITaxon:1598", "Limosilactobacillus reuteri")]
        if name == "Limosilactobacillus reuteri" else [], "more": False}
    assert species_taxa(["Limosilactobacillus reuteri", "Lactobacillus plantarum"]) == \
        {"Limosilactobacillus reuteri": "NCBITaxon:1598"}


def species_data(afp, tfp=None, wb_list=None):
    data = CaltechData()
    data.species_taxon = dict(wb_list or {"Caenorhabditis elegans": "NCBITaxon:6239"})
    data.tables = {"afp_species": {"00000001": Row(afp, "t")}}
    if tfp is not None:
        data.tables["tfp_species"] = {"00000001": Row(tfp, "t")}
    return data


def species_tag(entity, note, negated=False, tag_id=1):
    return {"topic_entity_tag_id": tag_id, "topic": "ATP:0000123", "entity": entity, "note": note,
            "negated": negated}


def test_save_sync_takes_the_form_taxon_first():
    data = species_data("Lactobacillus reuteri", wb_list={"Lactobacillus reuteri": "NCBITaxon:9999"})
    with mock.patch.object(ack_form_abc, "species_taxa") as taxa:
        ack_form_abc.add_species_taxa(data, "00000001", {"Lactobacillus reuteri": "NCBITaxon:1598"},
                                      [species_tag("NCBITaxon:7777", "Lactobacillus reuteri ( NCBITaxon:7777 )")])
    assert data.species_taxon["Lactobacillus reuteri"] == "NCBITaxon:1598"
    taxa.assert_not_called()


def test_save_sync_takes_the_abc_tag_taxon_before_the_wb_list():
    data = species_data("Lactobacillus reuteri", wb_list={"Lactobacillus reuteri": "NCBITaxon:9999"})
    with mock.patch.object(ack_form_abc, "species_taxa") as taxa:
        ack_form_abc.add_species_taxa(data, "00000001", {},
                                      [species_tag("NCBITaxon:1598", "Lactobacillus reuteri ( NCBITaxon:1598 )"),
                                       species_tag("NCBITaxon:5", "Other ( NCBITaxon:5 )", negated=True)])
    assert data.species_taxon["Lactobacillus reuteri"] == "NCBITaxon:1598"
    assert "Other" not in data.species_taxon
    taxa.assert_not_called()


def test_save_sync_looks_up_by_name_only_without_abc_data():
    data = species_data("Caenorhabditis elegans | Limosilactobacillus reuteri", tfp="Pristionchus pacificus")
    with mock.patch.object(ack_form_abc, "species_taxa", return_value={"Limosilactobacillus reuteri":
                                                                       "NCBITaxon:1598"}) as taxa:
        ack_form_abc.add_species_taxa(data, "00000001", {}, [])
    assert taxa.call_args.args[0] == {"Limosilactobacillus reuteri", "Pristionchus pacificus"}
    assert data.species_taxon["Limosilactobacillus reuteri"] == "NCBITaxon:1598"
    assert data.species_taxon["Caenorhabditis elegans"] == "NCBITaxon:6239"


def test_abc_errors_are_raised():
    with mock.patch.object(abc_autocomplete, "get_authentication_token", return_value="t"), \
            mock.patch.object(abc_autocomplete.requests, "get") as get:
        get.return_value.status_code = 502
        get.return_value.text = "species search failed"
        with pytest.raises(ABCRequestError):
            abc_autocomplete.search_abc("species", "x")
