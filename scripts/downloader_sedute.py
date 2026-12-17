from tqdm.auto import tqdm
import pandas as pd
import time
from urllib.error import HTTPError
from SPARQLWrapper import SPARQLWrapper, JSON
from src.config import (
    HTTP_ACCEPT,
    HTTP_USER_AGENT,
    SPARQL_ENDPOINT,
    SPARQL_REQUEST_MIN_DELAY_SECONDS,
    SPARQL_RETRY_MAX_WAIT_SECONDS,
    SPARQL_TIMEOUT,
)


def parse_sparql_results(results):
    parsed_results = []
    for result in results["results"]["bindings"]:
        parsed_result = {}
        for key, value in result.items():
            if isinstance(value, dict) and "value" in value:
                parsed_result[key] = value["value"].strip()
            else:
                parsed_result[key] = value.strip()
        parsed_results.append(parsed_result)
    return parsed_results


def merge_urls(row):
    url_list = []
    if pd.notna(row["seduta_relation"]):
        url_list.append(row["seduta_relation"])
    if pd.notna(row["seduta_reference"]):
        url_list.append(row["seduta_reference"])
    return url_list


sparql = SPARQLWrapper(SPARQL_ENDPOINT)
sparql.setReturnFormat(JSON)
sparql.setMethod("POST")
sparql.setTimeout(SPARQL_TIMEOUT)
sparql.addCustomHttpHeader("User-Agent", HTTP_USER_AGENT)
sparql.addCustomHttpHeader(
    "Accept", f"application/sparql-results+json,{HTTP_ACCEPT};q=0.8"
)
sparql.addCustomHttpHeader("Connection", "close")
last_sparql_request_time = 0.0


def respect_sparql_delay():
    global last_sparql_request_time

    elapsed = time.monotonic() - last_sparql_request_time
    wait_seconds = SPARQL_REQUEST_MIN_DELAY_SECONDS - elapsed
    if wait_seconds > 0:
        time.sleep(wait_seconds)
    last_sparql_request_time = time.monotonic()


def query_with_retry(max_retries=10, initial_wait=2):
    wait_time = initial_wait
    for attempt in range(max_retries):
        try:
            respect_sparql_delay()
            result = sparql.queryAndConvert()
            if isinstance(result, bytes):
                raise ValueError("endpoint returned raw bytes")
            return result
        except Exception as e:
            is_retryable = isinstance(e, ValueError) or (
                isinstance(e, HTTPError) and e.code in [408, 429, 500, 502, 503, 504]
            )
            if attempt == max_retries - 1 or not is_retryable:
                raise

            print(
                f"SPARQL request failed with {e}. "
                f"Retrying in {wait_time} seconds... "
                f"(Attempt {attempt + 1}/{max_retries})"
            )
            time.sleep(wait_time)
            wait_time = min(wait_time * 2, SPARQL_RETRY_MAX_WAIT_SECONDS)

q_legislature = """
    SELECT DISTINCT ?legislatura
    WHERE {
        ?legislatura rdf:type <http://dati.camera.it/ocd/legislatura> .
        ?legislatura dc:date ?date .
    }
    ORDER BY ?date
"""
sparql.setQuery(q_legislature)
legislature = parse_sparql_results(query_with_retry())

all_sedute = []
for legislatura in tqdm(legislature):
    leg_uri = legislatura["legislatura"]
    limit = 1000
    offset = 0

    while True:
        q_sedute = f"""
        PREFIX dcterms: <http://purl.org/dc/terms/>
        SELECT DISTINCT ?legislatura_uri ?seduta_uri ?seduta_date ?seduta_relation ?seduta_reference ?is_assemblea
        WHERE {{
            VALUES ?legislatura_uri {{ <{leg_uri}> }}
            
            ?seduta_uri rdf:type <http://dati.camera.it/ocd/seduta> .
            ?seduta_uri ocd:rif_leg ?legislatura_uri .
            OPTIONAL {{ ?seduta_uri dc:date ?seduta_date }}
            
            OPTIONAL {{ ?seduta_uri dc:relation ?seduta_relation }}
            OPTIONAL {{ ?seduta_uri dcterms:isReferencedBy ?seduta_reference }}
            
            BIND(IF(EXISTS {{ ?seduta_uri ocd:rif_assemblea [] }}, 1, 0) AS ?is_assemblea)
        }}
        LIMIT {limit}
        OFFSET {offset}
        """
        sparql.setQuery(q_sedute)
        sedute_batch = parse_sparql_results(query_with_retry())
        all_sedute.extend(sedute_batch)

        if len(sedute_batch) < limit:
            break
        offset += limit

all_sedute.sort(key=lambda x: x.get("seddate", ""))
all_sedute_df = pd.DataFrame(all_sedute)
all_sedute_df["seduta_url"] = all_sedute_df.apply(merge_urls, axis=1)
all_sedute_df = (
    all_sedute_df.groupby(
        ["legislatura_uri", "seduta_uri", "seduta_date", "is_assemblea"]
    )["seduta_url"]
    .sum()
    .reset_index()
)
all_sedute_df["seduta_url"] = all_sedute_df["seduta_url"].apply("|".join)

all_sedute_df = all_sedute_df[
    [
        "legislatura_uri",
        "seduta_uri",
        "seduta_date",
        "seduta_url",
        "is_assemblea",
    ]
]

all_sedute_df = all_sedute_df.sort_values(by=["seduta_date"])

all_sedute_df.to_csv("../data/convocations.csv", sep=";", index=False)
