import pandas as pd
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException

# --- Configuration ---
TARGET_URL = "https://storia.camera.it/lavori/regno-d-italia/leg-regno-XXX"

# --- Helper Function & Dictionary ---

# Dictionary to convert Italian month names to two-digit numbers
MONTH_MAP = {
    "gennaio": "01",
    "febbraio": "02",
    "marzo": "03",
    "aprile": "04",
    "maggio": "05",
    "giugno": "06",
    "luglio": "07",
    "agosto": "08",
    "settembre": "09",
    "ottobre": "10",
    "novembre": "11",
    "dicembre": "12",
}


def setup_driver():
    """Sets up the Selenium WebDriver."""
    print("Setting up Selenium WebDriver...")
    options = webdriver.ChromeOptions()
    options.add_argument("--headless")
    service = Service(ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service, options=options)
    return driver


def scrape_data(driver):
    """Main function to perform the scraping logic."""
    driver.get(TARGET_URL)
    print(f"Opened page: {TARGET_URL}")

    all_sedute = []

    # --- Outer Loop: Iterate through each "rigaRegno" ---
    num_riga_regno = len(driver.find_elements(By.CSS_SELECTOR, "div.rigaRegno"))
    print(f"Found {num_riga_regno} main sections (div.rigaRegno).")

    for i in range(num_riga_regno):
        print(f"\n--- Processing main section {i + 1}/{num_riga_regno} ---")

        # Re-find the element in each iteration to avoid StaleElementReferenceException
        riga_regno_divs = driver.find_elements(By.CSS_SELECTOR, "div.rigaRegno")
        riga_regno_to_click = riga_regno_divs[i]

        # 1. Get the year from the 'name' attribute of the first <a> tag
        try:
            year = riga_regno_to_click.find_element(By.TAG_NAME, "a").get_attribute(
                "name"
            )
            print(f"Year found: {year}")
        except Exception as e:
            print(f"Could not find year for section {i + 1}. Skipping. Error: {e}")
            continue

        # 2. Click on the div to expand the calendar
        if i > 0:
            print("Clicking to expand calendar...")
            riga_regno_to_click.click()

        try:
            # Wait for the calendar block to become visible after the click
            blocco_calendario = WebDriverWait(driver, 10).until(
                lambda _: riga_regno_to_click.find_element(
                    By.CSS_SELECTOR, "div.bloccoCalendario"
                )
            )
            print("Calendar block is now visible.")
        except TimeoutException:
            print("Calendar block did not appear after click. Skipping this section.")
            # It's good practice to click again to collapse it, if that's the page's behavior
            try:
                riga_regno_to_click.click()
            except Exception:
                pass
            continue

        # --- Month Loop: Iterate through each "mese" in the calendar ---
        mese_divs = blocco_calendario.find_elements(By.CSS_SELECTOR, "div.mese")
        for mese_div in mese_divs:

            # 3. Get the month name
            month_name_raw = mese_div.find_element(
                By.CSS_SELECTOR, "div.meseNome"
            ).text.strip()
            month = MONTH_MAP.get(month_name_raw)
            if not month:
                print(f"Warning: Unknown month '{month_name_raw}'. Skipping.")
                continue

            print(f"  Processing month: {month_name_raw}")

            # --- Day Loop: Iterate through each "evento1" list item ---
            event_lis = mese_div.find_elements(By.CSS_SELECTOR, "li.evento1")

            # Again, we loop by index because clicking will change the page state
            for event in event_lis:
                day = event.find_element(By.TAG_NAME, "a").text.strip()
                day_padded = day.zfill(
                    2
                )  # zfill adds a leading zero if needed (e.g., '1' -> '01')

                seduta_date = f"{year}{month}{day_padded}"
                print(
                    f"    Found day: {day}. Date: {seduta_date}. Clicking for details..."
                )

                # 5. Click on the day's <li> element
                event.click()

                # 6. Wait for the detailed event view to appear
                detailed_view = WebDriverWait(driver, 10).until(
                    lambda _: riga_regno_to_click.find_element(
                        By.CSS_SELECTOR, "div.eventoSelezionato.eventoLavori"
                    )
                )

                url_lists = detailed_view.find_elements(By.TAG_NAME, "ul")
                found_urls_for_day = 0
                for ul in url_lists:
                    items = ul.find_elements(By.CSS_SELECTOR, "li.txtGruppo3")
                    for item in items:
                        for a in item.find_elements(By.TAG_NAME, "a"):
                            url = a.get_attribute("href")
                            if url and "DC" in url:
                                result = {
                                    "seduta_date": seduta_date,
                                    "seduta_url": url,
                                }
                                all_sedute.append(result)
                                print(f"      ✓ Saved URL: {url}")
                                found_urls_for_day += 1
                if found_urls_for_day == 0:
                    print("      - No URLs found for this day.")
    return all_sedute


# --- Main Execution ---
if __name__ == "__main__":
    driver = setup_driver()
    collected_data = []
    try:
        collected_data = scrape_data(driver)
    except Exception as e:
        print(f"\nAn unexpected error occurred: {e}")
    finally:
        print("\nScraping finished. Closing WebDriver.")
        driver.quit()

    print("\n--- SCRAPING COMPLETE ---")
    if collected_data:
        df = pd.DataFrame(collected_data)
        print(f"Total records found: {len(df)}")
        output_filename = "../data/convocations_30_regno.csv"
        df.to_csv(output_filename, index=False, encoding="utf-8")
    else:
        print("No data was collected.")
