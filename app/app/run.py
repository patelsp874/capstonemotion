import re
from pathlib import Path

import pandas as pd
import spacy
from spacy.matcher import PhraseMatcher


# --------------------------------------------------
# SETTINGS
# --------------------------------------------------

DATA_DIR = Path(__file__).resolve().parent / "Glovedata"
EXTENSIONS = {".xlsx"}


def find_workbook(data_dir: Path = DATA_DIR) -> Path:
    """Return the single spreadsheet inside data_dir."""
    if not data_dir.is_dir():
        raise FileNotFoundError(f"No such folder: {data_dir}")

    candidates = [
        p for p in data_dir.iterdir()
        if p.is_file()
        and p.suffix.lower() in EXTENSIONS
        and not p.name.startswith((".", "~$"))
    ]

    if not candidates:
        raise FileNotFoundError(f"No .xlsx/.xlsm file found in {data_dir}")

    if len(candidates) > 1:
        names = ", ".join(sorted(p.name for p in candidates))
        raise ValueError(
            f"Expected one workbook in {data_dir}, found {len(candidates)}: {names}"
        )

    return candidates[0]


FILE_PATH = find_workbook(DATA_DIR)

TOP_N = 50
MIN_UNIQUE = 2
MAX_UNIQUE = 400


# --------------------------------------------------
# 1. LOAD EXCEL DATA
# --------------------------------------------------

df = pd.read_excel(FILE_PATH)


# --------------------------------------------------
# 2. PROFILE COLUMNS
# --------------------------------------------------

summary = pd.DataFrame({
    "occupied_rows": df.notna().sum(),
    "occupancy_pct": (df.notna().mean() * 100).round(2),
    "unique_values": df.nunique(dropna=True),
})
# --------------------------------------------------
# 3. FIND CATEGORICAL ATTRIBUTE CANDIDATES
# --------------------------------------------------

qualifying = summary[

    (summary["unique_values"] >= MIN_UNIQUE) &

    (summary["unique_values"] <= MAX_UNIQUE)

]


# Most populated attributes first

qualifying = qualifying.sort_values(

    "occupied_rows",

    ascending=False

)


# Take top 20

top20 = qualifying.head(TOP_N)


# --------------------------------------------------
# 4. BUILD ATTRIBUTE DICTIONARY
# --------------------------------------------------

attribute_dict = {}


for column in top20.index:

    values = (

        df[column]

        .dropna()

        .astype(str)

        .str.strip()

        .unique()

        .tolist()

    )

    attribute_dict[column] = values


# --------------------------------------------------
# 5. BUILD REVERSE VALUE DICTIONARY
# --------------------------------------------------
#
# Example:
#
# "nitrile":
# [
#     "Coating Material",
#     "Glove Material"
# ]
#
# This lets us preserve ambiguous matches.
# --------------------------------------------------

value_to_attributes = {}


for attribute, values in attribute_dict.items():

    for value in values:

        normalized_value = value.lower()

        if normalized_value not in value_to_attributes:

            value_to_attributes[normalized_value] = []

        value_to_attributes[normalized_value].append(attribute)


# --------------------------------------------------
# 6. CREATE SPACY PHRASE MATCHER
# --------------------------------------------------

nlp = spacy.blank("en")


matcher = PhraseMatcher(

    nlp.vocab,

    attr="LOWER"

)


# --------------------------------------------------
# 7. ADD ALL UNIQUE VALUES TO MATCHER
# --------------------------------------------------
#
# We match values instead of attributes here because
# the same value may belong to multiple attributes.
# --------------------------------------------------

for value in value_to_attributes.keys():

    pattern = nlp.make_doc(value)

    matcher.add(

        value,

        [pattern]

    )


# --------------------------------------------------
# 8. EXACT ID REGEX PATTERNS
# --------------------------------------------------

id_patterns = {

    "PIM_ID":
        r"(?<![A-Za-z0-9])s\d{8}(?![A-Za-z0-9])",

    "MOTION_ITEM_NUMBER":
        r"(?<![A-Za-z0-9])\d{7}(?![A-Za-z0-9])"

}


# --------------------------------------------------
# 9. EXTRACT CATEGORICAL ATTRIBUTES
# --------------------------------------------------

def extract_categorical_attributes(query):

    doc = nlp(query)

    matches = matcher(doc)

    results = []


    for match_id, start, end in matches:

        matched_value = doc[start:end].text

        normalized_value = matched_value.lower()


        possible_attributes = value_to_attributes[
            normalized_value
        ]


        results.append({

            "value": matched_value,

            "possible_attributes": possible_attributes

        })


    return results


# --------------------------------------------------
# 10. EXTRACT IDS
# --------------------------------------------------

def extract_ids(query):

    results = []


    for attribute, pattern in id_patterns.items():

        matches = re.findall(

            pattern,

            query,

            flags=re.IGNORECASE

        )


        for value in matches:

            results.append({

                "attribute": attribute,

                "value": value

            })


    return results


# --------------------------------------------------
# 11. COMBINED EXTRACTION FUNCTION
# --------------------------------------------------

def extract_query(query):

    categorical_results = (
        extract_categorical_attributes(query)
    )

    id_results = extract_ids(query)


    return {

        "categorical_matches":
            categorical_results,

        "id_matches":
            id_results

    }


# --------------------------------------------------
# 12. USER QUERY
# --------------------------------------------------

query = input(

    "Enter search query: "

)


# --------------------------------------------------
# 13. RUN EXTRACTION
# --------------------------------------------------

results = extract_query(query)


# --------------------------------------------------
# 14. PRINT CATEGORICAL MATCHES
# --------------------------------------------------

print("\nCATEGORICAL MATCHES:")


for result in results["categorical_matches"]:

    print()

    print(
        "Value:",
        result["value"]
    )

    print(
        "Possible Attributes:"
    )


    for attribute in result["possible_attributes"]:

        print(
            " -",
            attribute
        )


# --------------------------------------------------
# 15. PRINT ID MATCHES
# --------------------------------------------------

print("\nID MATCHES:")


for result in results["id_matches"]:

    print(

        result["attribute"],

        "->",

        result["value"]

    )