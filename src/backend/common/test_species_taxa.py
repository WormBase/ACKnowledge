from src.backend.common.species_taxa import names_without_ids, split_form_species, tag_species_taxa, with_taxon_ids


def test_split_form_species_keeps_names_for_caltech():
    value, taxa = split_form_species("54126;%;Pristionchus pacificus | Caenorhabditis elegans")
    assert value == "Pristionchus pacificus | Caenorhabditis elegans"
    assert taxa == {"Pristionchus pacificus": "NCBITaxon:54126"}


def test_split_form_species_of_an_empty_list():
    assert split_form_species("") == ("", {})


def test_tag_species_taxa_reads_the_notes():
    tags = [{"topic_entity_tag_id": 2, "topic": "ATP:0000123", "entity": "NCBITaxon:1598",
             "note": "Lactobacillus reuteri ( NCBITaxon:1598 )", "negated": False},
            {"topic_entity_tag_id": 3, "topic": "ATP:0000123", "entity": "NCBITaxon:6239",
             "note": "C. elegans ( NCBITaxon:6239 )", "negated": True},
            {"topic_entity_tag_id": 4, "topic": "ATP:0000005", "entity": "WB:WBGene00000897",
             "note": "daf-1 ( WB:WBGene00000897 )", "negated": False}]
    assert tag_species_taxa(tags) == {"Lactobacillus reuteri": "NCBITaxon:1598"}


def test_with_taxon_ids_gives_the_form_format():
    value = "Lactobacillus reuteri | NCBITaxon:13349 | Unknown sp. | 6239;%;Caenorhabditis elegans"
    assert with_taxon_ids(value, {"Lactobacillus reuteri": "NCBITaxon:1598"}) == \
        "1598;%;Lactobacillus reuteri | 13349;%;NCBITaxon:13349 | Unknown sp. | 6239;%;Caenorhabditis elegans"
    assert with_taxon_ids("", {}) == ""
    assert with_taxon_ids(None, {}) is None


def test_names_without_ids():
    assert names_without_ids("6239;%;Caenorhabditis elegans | Unknown sp. | NCBITaxon:5") == ["Unknown sp."]
