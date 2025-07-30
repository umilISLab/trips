import os
import json
import re
import time
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

# --- Configuration ---
BASE_URL = "https://storia.camera.it"
STARTING_URL = f"{BASE_URL}/deputati?da=0#nav"
OUTPUT_FILE = "../data/legislature_deputati.json"
REQUEST_DELAY_S = 0.1
TOTAL_DEPUTIES = 11813

# --- Helper Functions ---


def get_soup(url):
    """Makes a request to a URL and returns a BeautifulSoup object."""
    try:
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        return BeautifulSoup(response.content, "lxml")
    except requests.RequestException as e:
        print(f"Error fetching URL {url}: {e}")
        return None


def get_total_pages(soup):
    """
    Parses a 'paginazione' div to find the total number of pages.
    Example text: 'pagina <strong>1</strong> di 591'
    """
    paginazione_div = soup.find("div", class_="paginazione")
    if not paginazione_div:
        return 1  # If there's no pagination div, there's only one page.

    # Use a regular expression to find the number after 'di'
    match = re.search(r"di\s+(\d+)", paginazione_div.get_text())
    if match:
        return int(match.group(1))
    return 1  # Fallback if parsing fails


def scrape_legislation_from_activity_pages(activity_start_url):
    """
    Scrapes all pages for a specific legislative activity, handling pagination.
    Returns a set of legislation titles.
    """
    legislation_titles = set()
    current_soup = get_soup(activity_start_url)
    if not current_soup:
        return legislation_titles

    total_activity_pages = get_total_pages(current_soup)
    for page_index in range(total_activity_pages):
        # If we are on the first page, we can use the current soup.
        if page_index > 0:
            next_link = current_soup.select_one(
                'div.paginazione a[title="accedi alla pagina successiva dell\'elenco"]'
            )
            if not next_link or not next_link.has_attr("href"):
                break
            next_page_url = urljoin(activity_start_url, next_link["href"])
            current_soup = get_soup(next_page_url)
            if not current_soup:
                break
        # Extract legislation titles from the current page
        for item in current_soup.find_all("li", class_="titDatiIntNuova"):
            title = " ".join(item.get_text(strip=True).split())
            if title and "Sessione" not in title:
                legislation_titles.add(title)
        time.sleep(REQUEST_DELAY_S)

    return legislation_titles


def load_existing_data(filepath):
    """Loads existing data from the JSON file if it exists."""
    if not os.path.exists(filepath):
        print("No existing data file found. Starting fresh.")
        return {}

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
            # Convert lists back to sets for efficient processing
            for uri, legislations in data.items():
                data[uri] = set(legislations)
            print(f"Successfully loaded {len(data)} existing records from {filepath}.")
            return data
    except (json.JSONDecodeError, IOError) as e:
        print(f"Could not read or parse {filepath}: {e}. Starting fresh.")
        return {}


def save_data(filepath, data):
    """Saves the current state of the data to the JSON file."""
    data_to_save = {uri: list(legislations) for uri, legislations in data.items()}
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data_to_save, f, ensure_ascii=False, indent=4)
    except IOError as e:
        print(f"\nError saving data to {filepath}: {e}")


def main():
    """Main function to run the web scraper."""
    print("--- Starting Scraper for Camera dei Deputati ---")

    # 1. Get the total number of main listing pages
    print(f"Fetching initial page to determine total pages: {STARTING_URL}")
    initial_soup = get_soup(STARTING_URL)
    if not initial_soup:
        print("Could not fetch the starting page. Aborting.")
        return

    total_main_pages = get_total_pages(initial_soup)
    print(f"Found {total_main_pages} pages of deputies to scrape.")

    # This will store the final data: {deputy_uri: {set_of_legislations}}
    all_deputies_data = load_existing_data(OUTPUT_FILE)

    # 2. Iterate through all main listing pages
    for page_index in tqdm(range(total_main_pages), desc="Scraping Main Pages"):
        if len(all_deputies_data) == TOTAL_DEPUTIES:
            print("All deputies already processed. Exiting.")
            break

        offset = page_index * 20
        page_url = f"{BASE_URL}/deputati?da={offset}#nav"

        main_list_soup = get_soup(page_url)
        if not main_list_soup:
            continue

        # 3. Find all deputy links on the current page
        deputy_links = []
        for ul_class in ["deputatiSx", "deputatiDx"]:
            ul = main_list_soup.find("ul", class_=ul_class)
            if ul:
                deputy_links.extend(ul.find_all("a", href=True))

        # 4. Process each deputy on the page
        for link_tag in tqdm(
            deputy_links, desc=f"  Deputies on Page {page_index+1}", leave=False
        ):
            deputy_page_url = urljoin(BASE_URL, link_tag["href"])

            deputy_soup = get_soup(deputy_page_url)
            if not deputy_soup:
                continue

            # 5. Get the unique deputy URI
            azioni_div = deputy_soup.find("div", class_="azioni")
            scarica_link = azioni_div.find("a", class_="scarica", href=True)
            deputy_uri = scarica_link["href"]

            if deputy_uri in all_deputies_data:
                continue

            # This will hold all legislation for the current deputy
            deputy_legislations = set()

            # 6. Find all legislative activity boxes
            activity_boxes = deputy_soup.find_all(
                "div", class_="boxA boxADeputato navi"
            )

            for box in activity_boxes:
                activity_link_tag = box.find("a", href=True)
                if activity_link_tag:
                    activity_url = urljoin(deputy_page_url, activity_link_tag["href"])
                    # 7. Scrape the activity pages (this handles pagination internally)
                    titles = scrape_legislation_from_activity_pages(activity_url)
                    deputy_legislations.update(titles)

            # 8. Store the collected data
            # The key is the URI, the value is the set of legislation
            all_deputies_data[deputy_uri] = deputy_legislations
            time.sleep(REQUEST_DELAY_S)

        tqdm.write(
            f"Page {page_index + 1} complete. Saving progress... ({len(all_deputies_data)} total records)"
        )
        save_data(OUTPUT_FILE, all_deputies_data)

    print("\n--- Scraping Complete ---")
    print(f"Successfully processed {len(all_deputies_data)} deputies.")


# --- Run the scraper ---
if __name__ == "__main__":
    main()
