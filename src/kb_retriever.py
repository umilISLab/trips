import json
import time
from collections import defaultdict
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import List, Dict, Any
import re
from urllib.error import HTTPError
from SPARQLWrapper import SPARQLWrapper, JSON
from SPARQLWrapper.SPARQLExceptions import EndPointNotFound

from .config import (
    HTTP_ACCEPT,
    HTTP_USER_AGENT,
    SPARQL_ENDPOINT,
    SPARQL_REQUEST_MIN_DELAY_SECONDS,
    SPARQL_RETRY_MAX_WAIT_SECONDS,
    SPARQL_TIMEOUT,
)

DEPUTATI_FILE = "./data/legislature_deputati.json"
SENATO_FILE = "./data/legislature_senatori.json"
MAP_FILE = "./data/legislature_map.json"


class KnowledgeBaseRetriever:
    def __init__(self):
        self.sparql = SPARQLWrapper(SPARQL_ENDPOINT)
        self.sparql.setReturnFormat(JSON)
        self.sparql.setMethod("POST")
        self.sparql.setTimeout(SPARQL_TIMEOUT)
        self.sparql.addCustomHttpHeader("User-Agent", HTTP_USER_AGENT)
        self.sparql.addCustomHttpHeader(
            "Accept", f"application/sparql-results+json,{HTTP_ACCEPT};q=0.8"
        )
        self.sparql.addCustomHttpHeader("Connection", "close")
        self._last_sparql_request_time = 0.0

        # Load data from JSON files
        with open(DEPUTATI_FILE, "r", encoding="utf-8") as f:
            self.legislature_deputati = json.load(f)
        with open(SENATO_FILE, "r", encoding="utf-8") as f:
            self.legislature_senatori = json.load(f)
        with open(MAP_FILE, "r", encoding="utf-8") as f:
            self.legislature_map = json.load(f)

    def _respect_sparql_delay(self) -> None:
        elapsed = time.monotonic() - self._last_sparql_request_time
        wait_seconds = SPARQL_REQUEST_MIN_DELAY_SECONDS - elapsed
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        self._last_sparql_request_time = time.monotonic()

    @staticmethod
    def _retry_after_seconds(error: Exception, fallback_seconds: int) -> int:
        headers = getattr(error, "headers", None) or getattr(error, "hdrs", None)
        retry_after = headers.get("Retry-After") if headers else None
        if not retry_after:
            return fallback_seconds

        try:
            return max(int(retry_after), fallback_seconds)
        except ValueError:
            try:
                retry_time = parsedate_to_datetime(retry_after)
                delta = retry_time.timestamp() - time.time()
                return max(int(delta), fallback_seconds)
            except (TypeError, ValueError, OverflowError):
                return fallback_seconds

    def _execute_query_with_retry(self, max_retries=10, initial_wait=2):
        """
        Executes the SPARQL query with automatic retries on transient HTTP and
        endpoint errors, or malformed responses (e.g. text/plain error pages).
        Implements exponential backoff strategy.
        """
        wait_time = initial_wait
        for attempt in range(max_retries):
            try:
                self._respect_sparql_delay()
                result = self.sparql.queryAndConvert()
                # When the endpoint responds with an unexpected content type (e.g.
                # text/plain error page), SPARQLWrapper returns raw bytes instead of
                # a parsed dict. Treat this as a transient error and retry.
                if isinstance(result, bytes):
                    reason = "endpoint returned raw bytes (unexpected content type)"
                    if attempt == max_retries - 1:
                        print(
                            f"SPARQL Query failed after {max_retries} attempts. Error: {reason}"
                        )
                        raise ValueError(reason)
                    print(
                        f"SPARQL request failed: {reason}. "
                        f"Retrying in {wait_time} seconds... (Attempt {attempt + 1}/{max_retries})"
                    )
                    time.sleep(wait_time)
                    wait_time = min(wait_time * 2, SPARQL_RETRY_MAX_WAIT_SECONDS)
                    continue
                return result
            except Exception as e:
                # SPARQLWrapper translates HTTP 404 responses into
                # EndPointNotFound. The Camera endpoint can return those
                # transiently even after earlier queries have succeeded, so
                # retry them with the same bounded backoff as transient HTTP
                # failures.
                is_retryable = isinstance(e, EndPointNotFound) or (
                    isinstance(e, HTTPError)
                    and e.code in [408, 429, 500, 502, 503, 504]
                )

                # If it's the last attempt or not a retryable error, raise it
                if attempt == max_retries - 1 or not is_retryable:
                    print(
                        f"SPARQL Query failed after {attempt + 1} attempts. Error: {e}"
                    )
                    raise e

                print(
                    f"SPARQL request failed with {e}. Retrying in {wait_time} seconds... (Attempt {attempt + 1}/{max_retries})"
                )
                time.sleep(self._retry_after_seconds(e, wait_time))
                wait_time = min(
                    wait_time * 2,
                    SPARQL_RETRY_MAX_WAIT_SECONDS,
                )

    def query(self, sparql_query: str) -> List[Dict[str, Any]]:
        """Runs a SELECT query with the retry/backoff policy; returns rows as plain dicts."""
        self.sparql.setQuery(sparql_query)
        return self._parse_sparql_results(self._execute_query_with_retry())

    def _parse_sparql_results(self, results: Dict[str, Any]) -> List[Dict[str, Any]]:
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

    def _check_person(self, person: Dict[str, Any]):
        """
        Checks if the person dictionary has the required fields.
        If not, it raises a ValueError.
        """
        # If fullname, name, and surname are all present, return as is
        if ("fullname" in person) and ("name" in person) and ("surname" in person):
            return person

        # If everything is missing, return None
        if not any(key in person for key in ["fullname", "name", "surname"]):
            return None

        # Concatenate name and surname if fullname is missing
        if ("fullname" not in person) and ("name" in person) and ("surname" in person):
            person["fullname"] = person["name"] + " " + person["surname"]
            return person

        # If fullname is present but name and surname are missing, split fullname
        if (
            ("fullname" in person)
            and ("name" not in person)
            and ("surname" not in person)
        ):
            name_parts = person["fullname"].split()
            if len(name_parts) >= 2:
                person["name"] = name_parts[0]
                person["surname"] = " ".join(name_parts[1:])
            else:
                person["surname"] = person["fullname"]
                person["name"] = ""
            return person

        # If fullname and name are present, infer surname
        if ("fullname" in person) and ("name" in person) and ("surname" not in person):
            person["surname"] = person["fullname"].replace(person["name"], "").strip()
            return person

        # If fullname and surname are present, infer name
        if ("fullname" in person) and ("surname" in person) and ("name" not in person):
            person["name"] = person["fullname"].replace(person["surname"], "").strip()
            return person

        if (
            ("fullname" not in person)
            and ("name" not in person)
            and ("surname" in person)
        ):
            # If only surname is present, we cannot infer name or fullname
            person["fullname"] = person["surname"]
            person["name"] = ""
            return person

        if (
            ("fullname" not in person)
            and ("name" in person)
            and ("surname" not in person)
        ):
            # If only name is present, we cannot infer surname or fullname
            person["fullname"] = person["name"]
            person["surname"] = ""
            return person

    def get_people_in_session(self, session_uri: str, session_date: str):
        """
        Retrieves and merges information about people active in a given parliamentary session.
        Returns a dictionary where keys are person URIs.
        """
        print(f"Querying Knowledge Base for session: {session_uri}")

        q_legislature = f"""
            SELECT DISTINCT ?leg
            WHERE {{
            VALUES ?seduta {{ <{session_uri}> }}
                    ?seduta ocd:rif_leg ?leg .
            }}
        """
        self.sparql.setQuery(q_legislature)
        leg_results = self._parse_sparql_results(self._execute_query_with_retry())
        time.sleep(1)

        json_politicians_uris = set()
        if leg_results:
            leg_uri = leg_results[0]["leg"]
            leg_name = self.legislature_map.get(leg_uri)
            if leg_name:
                # Find all politicians who served in that legislature from the JSON file
                for person_uri, legislatures in self.legislature_deputati.items():
                    if leg_name in legislatures:
                        json_politicians_uris.add(person_uri)

        # 1. Deputies
        q_deputies = f"""
            SELECT DISTINCT ?persona ?fullname ?name ?surname ?is_deputato
            WHERE {{
                VALUES ?seduta {{ <{session_uri}> }}
                VALUES ?seduta_date {{ <{str(session_date)}> }}
                ?seduta ocd:rif_assemblea ?assemblea .
                ?assemblea ocd:siComponeDi ?deputato_instance .
                ?deputato_instance ocd:rif_mandatoCamera ?mandatoCamera .
                ?mandatoCamera dc:date ?mandato_date_range .
                ?persona ocd:rif_mandatoCamera ?mandatoCamera .
                ?persona a foaf:Person .
                
                OPTIONAL {{ ?persona dc:title ?fullname }}
                OPTIONAL {{ ?persona foaf:firstName ?name }}
                OPTIONAL {{ ?persona foaf:surname ?surname }}
                
                # Extract start and end dates using STRBEFORE and STRAFTER
                BIND(STRBEFORE(?mandato_date_range, "-") AS ?mandato_start_str)
                BIND(STRAFTER(?mandato_date_range, "-") AS ?mandato_end_str)
                
                # Convert to integers for proper numerical comparison
                BIND(xsd:integer(?seduta_date) AS ?seduta_date_int)
                BIND(xsd:integer(?mandato_start_str) AS ?mandato_start_int)
                BIND(xsd:integer(?mandato_end_str) AS ?mandato_end_int)
                
                # Check if session date falls within mandate period
                FILTER(?seduta_date_int >= ?mandato_start_int && ?seduta_date_int <= ?mandato_end_int)
                
                BIND (1 AS ?is_deputato)
            }}"""
        self.sparql.setQuery(q_deputies)
        deputati = self._parse_sparql_results(self._execute_query_with_retry())
        time.sleep(1)

        # 2. Parliamentary Officers
        q_officers = f"""
                SELECT DISTINCT ?persona ?fullname ?name ?surname ?titoloUfficioParlamentare
                WHERE {{
                VALUES ?seduta {{ <{session_uri}> }}
                VALUES ?seduta_date {{ <{str(session_date)}> }}
                ?seduta ocd:rif_leg ?leg .
                ?leg (ocd:siComponeDi | ^ocd:rif_leg) ?organo .
                ?organo ocd:rif_ufficioParlamentare ?ufficioParlamentare .
                ?ufficioParlamentare dc:date ?ufficio_date_range .
                ?ufficioParlamentare ocd:rif_deputato ?deputato_instance .
                ?ufficioParlamentare dc:title ?titoloUfficioParlamentare .
                ?deputato_instance ocd:rif_mandatoCamera ?mandatoCamera .
                ?persona ocd:rif_mandatoCamera ?mandatoCamera .
                ?persona a foaf:Person .
                
                OPTIONAL {{ ?persona dc:title ?fullname }}
                OPTIONAL {{ ?persona foaf:firstName ?name }}
                OPTIONAL {{ ?persona foaf:surname ?surname }}
                
                # Extract start and end dates using STRBEFORE and STRAFTER
                BIND(STRBEFORE(?ufficio_date_range, "-") AS ?ufficio_start_str)
                BIND(STRAFTER(?ufficio_date_range, "-") AS ?ufficio_end_str)
                
                # Convert to integers for proper numerical comparison
                BIND(xsd:integer(?seduta_date) AS ?seduta_date_int)
                BIND(xsd:integer(?ufficio_start_str) AS ?ufficio_start_int)
                BIND(xsd:integer(?ufficio_end_str) AS ?ufficio_end_int)
                
                # Check if session date falls within ufficio parlamentare period
                FILTER(?seduta_date_int >= ?ufficio_start_int && ?seduta_date_int <= ?ufficio_end_int)
            }}"""
        self.sparql.setQuery(q_officers)
        ufficiali = self._parse_sparql_results(self._execute_query_with_retry())
        time.sleep(1)

        # 3. Members of Organs (e.g., committees)
        q_members_organs = f"""
            SELECT DISTINCT ?persona ?fullname ?name ?surname ?membroDi
            WHERE {{
                VALUES ?seduta {{ <{session_uri}> }}
                VALUES ?seduta_date {{ <{str(session_date)}> }}
                ?seduta ocd:rif_leg ?leg .
                ?leg (ocd:siComponeDi | ^ocd:rif_leg) ?organo .
                ?organo ocd:haMembro ?membro .
                ?organo dc:title ?membroDi .
                ?membro dc:date ?membro_date_range .
                ?membro ocd:rif_deputato ?deputato_instance .
                ?deputato_instance ocd:rif_mandatoCamera ?mandatoCamera .
                ?persona ocd:rif_mandatoCamera ?mandatoCamera .
                ?persona a foaf:Person .
                
                OPTIONAL {{ ?persona dc:title ?fullname }}
                OPTIONAL {{ ?persona foaf:firstName ?name }}
                OPTIONAL {{ ?persona foaf:surname ?surname }}
                
                # Extract start and end dates using STRBEFORE and STRAFTER
                BIND(STRBEFORE(?membro_date_range, "-") AS ?membro_start_str)
                BIND(STRAFTER(?membro_date_range, "-") AS ?membro_end_str)
                
                # Convert to integers for proper numerical comparison
                BIND(xsd:integer(?seduta_date) AS ?seduta_date_int)
                BIND(xsd:integer(?membro_start_str) AS ?membro_start_int)
                BIND(xsd:integer(?membro_end_str) AS ?membro_end_int)
                
                # Check if session date falls within membro period
                FILTER(?seduta_date_int >= ?membro_start_int && ?seduta_date_int <= ?membro_end_int)
            }}"""
        self.sparql.setQuery(q_members_organs)
        membri_organi = self._parse_sparql_results(self._execute_query_with_retry())
        time.sleep(1)

        # 4. Government Members active during the session
        q_gov_members = f"""
            SELECT DISTINCT ?persona ?fullname ?name ?surname ?titoloGoverno
            WHERE {{
                VALUES ?seduta {{ <{session_uri}> }}
                VALUES ?seduta_date {{ <{str(session_date)}> }}
                ?seduta ocd:rif_leg ?leg .
                ?leg ocd:rif_governo ?governo .
                ?governo dc:date ?dataGoverno .
                
                # Extract start and end dates for government period
                BIND(STRBEFORE(?dataGoverno, "-") AS ?governo_start_str)
                BIND(STRAFTER(?dataGoverno, "-") AS ?governo_end_str)
                
                # Convert to integers for proper numerical comparison
                BIND(xsd:integer(?seduta_date) AS ?seduta_date_int)
                BIND(xsd:integer(?governo_start_str) AS ?governo_start_int)
                BIND(xsd:integer(?governo_end_str) AS ?governo_end_int)
                
                # Check if session date falls within government period
                FILTER(?seduta_date_int >= ?governo_start_int && ?seduta_date_int <= ?governo_end_int)
                
                # Get government members
                ?governo ocd:rif_membroGoverno ?membroGoverno .
                ?membroGoverno dc:date ?dataMembro .
                ?membroGoverno ocd:rif_persona ?persona .
                ?persona dc:title ?fullname .
                ?membroGoverno dc:title ?titoloGoverno .
                
                OPTIONAL {{ ?persona dc:title ?fullname }}
                OPTIONAL {{ ?persona foaf:firstName ?name }}
                OPTIONAL {{ ?persona foaf:surname ?surname }}
                
                # Extract start and end dates for member period
                BIND(STRBEFORE(?dataMembro, "-") AS ?membro_start_str)
                BIND(STRAFTER(?dataMembro, "-") AS ?membro_end_str)
                
                # Convert member dates to integers for comparison
                BIND(xsd:integer(?membro_start_str) AS ?membro_start_int)
                BIND(xsd:integer(?membro_end_str) AS ?membro_end_int)
                
                # Check if session date falls within member period
                FILTER(?seduta_date_int >= ?membro_start_int && ?seduta_date_int <= ?membro_end_int)
            }}"""
        self.sparql.setQuery(q_gov_members)
        membri_governo = self._parse_sparql_results(self._execute_query_with_retry())
        time.sleep(1)

        persona_in_seduta = defaultdict(
            lambda: {
                "uri": None,
                "fullname": None,
                "name": None,
                "surname": None,
                "is_deputato": False,
                "ruoli_ufficio": [],
                "membro_organo": [],
                "cariche_governo": [],
            }
        )

        for d in deputati:
            d = self._check_person(d)
            if d is None:
                continue
            p_uri = d["persona"]
            persona_in_seduta[p_uri]["uri"] = p_uri
            persona_in_seduta[p_uri]["fullname"] = d["fullname"].upper()
            persona_in_seduta[p_uri]["name"] = d["name"].upper()
            persona_in_seduta[p_uri]["surname"] = d["surname"].upper()
            persona_in_seduta[p_uri]["is_deputato"] = d.get("is_deputato") == "1"

        for u in ufficiali:
            u = self._check_person(u)
            if u is None:
                continue
            p_uri = u["persona"]
            persona_in_seduta[p_uri]["uri"] = p_uri
            persona_in_seduta[p_uri]["fullname"] = (
                persona_in_seduta[p_uri]["fullname"] or u["fullname"].upper()
            )
            persona_in_seduta[p_uri]["name"] = (
                persona_in_seduta[p_uri]["name"] or u["name"].upper()
            )
            persona_in_seduta[p_uri]["surname"] = (
                persona_in_seduta[p_uri]["surname"] or u["surname"].upper()
            )
            persona_in_seduta[p_uri]["ruoli_ufficio"].append(
                re.split(r", dal [0-9]", u["titoloUfficioParlamentare"])[0].upper()
            )

        for m in membri_organi:
            m = self._check_person(m)
            if m is None:
                continue
            p_uri = m["persona"]
            persona_in_seduta[p_uri]["uri"] = p_uri
            persona_in_seduta[p_uri]["fullname"] = (
                persona_in_seduta[p_uri]["fullname"] or m["fullname"].upper()
            )
            persona_in_seduta[p_uri]["name"] = (
                persona_in_seduta[p_uri]["name"] or m["name"].upper()
            )
            persona_in_seduta[p_uri]["surname"] = (
                persona_in_seduta[p_uri]["surname"] or m["surname"].upper()
            )
            persona_in_seduta[p_uri]["membro_organo"].append(
                "MEMBRO DI " + m["membroDi"].upper()
            )

        for g in membri_governo:
            g = self._check_person(g)
            if g is None:
                continue
            p_uri = g["persona"]
            persona_in_seduta[p_uri]["uri"] = p_uri
            persona_in_seduta[p_uri]["fullname"] = (
                persona_in_seduta[p_uri]["fullname"] or g["fullname"].upper()
            )
            persona_in_seduta[p_uri]["name"] = (
                persona_in_seduta[p_uri]["name"] or g["name"].upper()
            )
            persona_in_seduta[p_uri]["surname"] = (
                persona_in_seduta[p_uri]["surname"] or g["surname"].upper()
            )
            persona_in_seduta[p_uri]["cariche_governo"].append(
                re.split(r", dal [0-9]", g["titoloGoverno"])[0].upper()
            )

        existing_uris = set(persona_in_seduta.keys())
        new_uris_to_fetch = json_politicians_uris - existing_uris
        if new_uris_to_fetch:
            values_clause = " ".join([f"<{uri}>" for uri in new_uris_to_fetch])
            q_new_politicians = f"""
                SELECT ?persona ?fullname ?name ?surname WHERE {{
                    VALUES ?persona {{ {values_clause} }}
                    ?persona a foaf:Person .
                    OPTIONAL {{ ?persona dc:title ?fullname }}
                    OPTIONAL {{ ?persona foaf:firstName ?name }}
                    OPTIONAL {{ ?persona foaf:surname ?surname }}
                }}
            """
            self.sparql.setQuery(q_new_politicians)
            new_politicians_data = self._parse_sparql_results(
                self._execute_query_with_retry()
            )
            time.sleep(1)

            for p_data in new_politicians_data:
                checked_p_data = self._check_person(p_data)
                if checked_p_data:
                    p_uri = checked_p_data["persona"]
                    persona_in_seduta[p_uri].update(
                        {
                            "uri": p_uri,
                            "fullname": checked_p_data["fullname"].upper(),
                            "name": checked_p_data["name"].upper(),
                            "surname": checked_p_data["surname"].upper(),
                            "is_deputato": True,
                        }
                    )

        return [Person(**p) for p in persona_in_seduta.values()]

    def get_people_in_senate(self, legislature: str):
        """
        Retrieves all senators active during a given legislature period.
        Returns a list of Person objects.
        """
        print(f"Querying Knowledge Base for senate legislature {legislature}.")

        leg_info = self.legislature_senatori.get(legislature)

        q_senators = f"""
            SELECT DISTINCT ?persona ?fullname ?name ?surname
            WHERE {{
                # Bind the User Range (Target)
                VALUES ?target_start_str {{ <{leg_info["start_date"].replace("-", "")}> }}
                VALUES ?target_end_str {{ <{leg_info["end_date"].replace("-", "")}> }}
                BIND(xsd:integer(?target_start_str) AS ?target_start_int)
                BIND(xsd:integer(?target_end_str) AS ?target_end_int)

                # Find Person and Mandate
                ?persona a foaf:Person .
                ?persona ocd:rif_mandatoSenato ?mandatoSenato .
                ?mandatoSenato dc:date ?mandato_date_range .

                # Optional Details
                OPTIONAL {{ ?persona dc:title ?fullname }}
                OPTIONAL {{ ?persona foaf:firstName ?name }}
                OPTIONAL {{ ?persona foaf:surname ?surname }}

                # Parse Mandate Dates (DB)
                BIND(STRBEFORE(?mandato_date_range, "-") AS ?mandato_start_str)
                BIND(STRAFTER(?mandato_date_range, "-") AS ?mandato_end_str)

                BIND(xsd:integer(?mandato_start_str) AS ?mandato_start_int)
                BIND(xsd:integer(?mandato_end_str) AS ?mandato_end_int) 

                FILTER(
                    ?target_start_int <= ?mandato_end_int && 
                    ?mandato_start_int <= ?target_end_int
                )
            }}"""
        self.sparql.setQuery(q_senators)
        senators = self._parse_sparql_results(self._execute_query_with_retry())
        time.sleep(1)

        people = []
        for s in senators:
            s = self._check_person(s)
            if s is None:
                continue
            p_uri = s["persona"]
            person = Person(
                uri=p_uri,
                fullname=s["fullname"].upper(),
                name=s["name"].upper(),
                surname=s["surname"].upper(),
                is_deputato=False,
                ruoli_ufficio=[],
                membro_organo=[],
                cariche_governo=(
                    ["PRESIDENTE: UFFICIO DI PRESIDENZA"]
                    if s["fullname"].upper() in leg_info.get("presidenti")
                    else []
                ),
            )
            people.append(person)

        return people


@dataclass
class Person:
    uri: str
    fullname: str
    name: str
    surname: str
    is_deputato: bool
    ruoli_ufficio: List[str]
    membro_organo: List[str]
    cariche_governo: List[str]

    def __post_init__(self):
        self.roles = ["DEPUTATO"] if self.is_deputato else []
        self.roles.extend(self.ruoli_ufficio)
        self.roles.extend(self.membro_organo)
        self.roles.extend(self.cariche_governo)

    def __eq__(self, value: object) -> bool:
        if not isinstance(value, Person):
            return False
        return self.uri == value.uri

    def __hash__(self) -> int:
        return hash(self.uri)
