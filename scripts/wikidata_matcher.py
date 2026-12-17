import time
import pandas as pd
import requests
from tqdm import tqdm

with open("../data/deputati_uris.txt", "r") as file:
    deputati_uris = [line.strip() for line in file.readlines()]


def get_wikidata_info_in_batches(list_of_uris: list, batch_size: int = 100) -> list:
    """
    Queries Wikidata in batches for a large list of URIs to find their
    corresponding entity ID and political party (P102).

    Args:
        list_of_uris: A list of string URIs to look up.
        batch_size: The number of URIs to process in each query.

    Returns:
        A list of dictionaries, each containing the results for one URI.
    """
    if not list_of_uris:
        return []

    endpoint_url = "https://query.wikidata.org/sparql"
    headers = {
        "User-Agent": "ItalianDeputies/1.0 (+https://github.com/umilISLab/TRIPS)",
        "Accept": "application/sparql-results+json",
    }

    # This will hold the results from all batches
    all_results_data = {}

    # Use tqdm for a progress bar
    print(f"Processing {len(list_of_uris)} URIs in batches of {batch_size}...")
    for i in tqdm(range(0, len(list_of_uris), batch_size)):
        # Create a batch
        batch_uris = list_of_uris[i : i + batch_size]

        # Construct the VALUES clause for the current batch
        values_clause = " ".join(
            [f'"{uri.split("persona.rdf/p")[1]}"' for uri in batch_uris]
        )

        query = f"""
        SELECT ?uri ?item ?party ?partyLabel WHERE {{
            VALUES ?uri {{ {values_clause} }}

            ?item wdt:P1341 ?uri.

            OPTIONAL {{
                {{
                    ?item wdt:P102 ?party. 
                }}
                UNION
                {{
                    FILTER NOT EXISTS {{ ?item wdt:P102 [] . }}
                    ?item wdt:P463 ?party.
                    ?party wdt:P31 wd:Q7278.
                }}
            }}

        SERVICE wikibase:label {{ bd:serviceParam wikibase:language "it,en". }}
        }}
        """

        try:
            # Use POST request to send the query in the request body
            response = requests.post(
                endpoint_url,
                headers=headers,
                data={"query": query},
            )
            response.raise_for_status()
            query_results = response.json()

            # Process the results for this batch
            for result in query_results["results"]["bindings"]:

                uri = "http://dati.camera.it/ocd/persona.rdf/p" + result["uri"]["value"]
                item_id = result["item"]["value"].split("/")[-1]
                party = result.get("party", {}).get("value", None)
                party_label = result.get("partyLabel", {}).get("value", None)

                if uri not in all_results_data:
                    all_results_data[uri] = {
                        "wikidata_uri": item_id,
                        "political_party": [],
                        "political_party_label": [],
                    }

                if party and party not in all_results_data[uri]["political_party"]:
                    all_results_data[uri]["political_party"].append(party)
                    all_results_data[uri]["political_party_label"].append(party_label)

        except requests.exceptions.RequestException as e:
            print(f"\nAn error occurred on a batch: {e}")
            print("Skipping this batch and continuing...")

        time.sleep(1)

    # Build the final list, ensuring all original URIs are present
    final_output = []
    print("\nCollating final results...")
    for uri in list_of_uris:
        if uri in all_results_data:
            parties = all_results_data[uri]["political_party"]
            party_labels = all_results_data[uri]["political_party_label"]

            final_output.append(
                {
                    "camera_uri": uri,
                    "wikidata_uri": all_results_data[uri]["wikidata_uri"],
                    "political_party": parties if parties else None,
                    "political_party_label": party_labels if party_labels else None,
                }
            )
        else:
            final_output.append(
                {
                    "camera_uri": uri,
                    "wikidata_uri": None,
                    "political_party": None,
                    "political_party_label": None,
                }
            )

    return final_output


# --- Main script execution ---

results_data = get_wikidata_info_in_batches(deputati_uris, batch_size=100)
df = pd.DataFrame(results_data)
print(df.head())

# SAVE DATA AS A JSON FILE
output_filename = "../data/wikidata_party_data.json"
df.to_json(output_filename, orient="records", indent=4, force_ascii=False)
print(f"\nDataFrame successfully saved to '{output_filename}'")

# SAVE DATA AS A CSV FILE
csv_output_filename = "../data/wikidata_party_data.csv"
df_for_csv = df.explode(["political_party", "political_party_label"]).reset_index(
    drop=True
)
df_for_csv.to_csv(csv_output_filename, index=False, encoding="utf-8-sig")
