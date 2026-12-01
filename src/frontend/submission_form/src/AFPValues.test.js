import {extractEntitiesFromTfpString, transformEntitiesIntoAfpString} from "./AFPValues";

it('stores a search result as id;%;name', () => {
    expect(transformEntitiesIntoAfpString(["CB2070 ( WBStrain00004369 )", "N2"], ""))
        .toEqual("WBStrain00004369;%;CB2070 | N2");
    expect(transformEntitiesIntoAfpString(["dpy-5 ( WBGene00001067 )"], "WBGene")).toEqual("00001067;%;dpy-5");
});

it('keeps a transgene whose label lists synonyms with " | " as one entity', () => {
    const label = "DAF-16A::GFP | GFP-DAF-16 | daf-16a::GFP ( WBTransgene00007443 )";
    const stored = transformEntitiesIntoAfpString([label, "nIs189 ( WBTransgene00001293 )"], "");
    expect(stored).toEqual("WBTransgene00007443;%;DAF-16A::GFP; GFP-DAF-16; daf-16a::GFP | WBTransgene00001293;%;nIs189");
    expect(extractEntitiesFromTfpString(stored, "")).toEqual([
        "DAF-16A::GFP; GFP-DAF-16; daf-16a::GFP ( WBTransgene00007443 )", "nIs189 ( WBTransgene00001293 )"]);
});
