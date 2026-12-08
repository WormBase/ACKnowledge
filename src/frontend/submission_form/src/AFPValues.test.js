import {extractEntitiesFromTfpString, transformEntitiesIntoAfpString} from "./AFPValues";

it('stores a search result as id;%;name', () => {
    expect(transformEntitiesIntoAfpString(["CB2070 ( WBStrain00004369 )", "N2"], ""))
        .toEqual("WBStrain00004369;%;CB2070 | N2");
    expect(transformEntitiesIntoAfpString(["dpy-5 ( WBGene00001067 )"], "WBGene")).toEqual("00001067;%;dpy-5");
});

it('stores a transgene whose label lists its synonyms with " | " as one entity, with its first name', () => {
    const label = "DAF-16A::GFP | GFP-DAF-16 | daf-16a::GFP ( WBTransgene00007443 )";
    const stored = transformEntitiesIntoAfpString([label, "nIs189 ( WBTransgene00001293 )"], "");
    expect(stored).toEqual("WBTransgene00007443;%;DAF-16A::GFP | WBTransgene00001293;%;nIs189");
    expect(extractEntitiesFromTfpString(stored, "")).toEqual([
        "DAF-16A::GFP ( WBTransgene00007443 )", "nIs189 ( WBTransgene00001293 )"]);
});

it('keeps the taxon id of each species, SCRUM-7039', () => {
    // a species picked in the autocomplete keeps its taxon; one listed by name only stays a name
    const stored = transformEntitiesIntoAfpString(["Pristionchus pacificus ( 54126 ) ", "Caenorhabditis elegans"], "");
    expect(stored).toEqual("54126;%;Pristionchus pacificus | Caenorhabditis elegans");
    expect(extractEntitiesFromTfpString(stored, "")).toEqual([
        "Pristionchus pacificus ( 54126 )", "Caenorhabditis elegans"]);
});
