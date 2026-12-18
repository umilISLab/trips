import json
import os
import glob
import re
from datetime import datetime
import streamlit as st
import pandas as pd

from src.sitting_names import SittingNamer

# --- Configuration ---
PROCESSED_DIR = "./output/processed"
CONVOCATIONS_FILE_PATH = "./data/convocations.csv"
PDF_VIEW_HEIGHT = 800  # pixels


@st.cache_data
def load_convocations_data():
    """Loads the convocations CSV file."""
    return pd.read_csv(
        CONVOCATIONS_FILE_PATH,
        sep=";",
    )


@st.cache_resource
def load_sitting_namer():
    """Maps Republic file ids (s{LL}{NNNN}) back to dati.camera.it seduta URIs."""
    return SittingNamer()


def get_document_options():
    """
    Scans the processed directory for JSON files, parses their names,
    sorts them by date, and returns formatted options for the selector.
    Returns a list of tuples: (display_name, filename, doc_id, pdf_id)
    """
    options = []
    json_files = glob.glob(os.path.join(PROCESSED_DIR, "*.json"))

    for filepath in json_files:
        filename = os.path.basename(filepath)
        # "<file id>-<YYYYMMDD>.json", e.g. "s120294-19951205.json" or
        # "sr01001-18480508.json" (see src/sitting_names.py); outputs written
        # before the index was dropped are "<file id>_<pdf index>-<YYYYMMDD>.json"
        stem, _, date_str = filename[: -len(".json")].rpartition("-")
        m = re.fullmatch(r"(.+?)(?:_(\d{2}))?", stem)
        doc_id, pdf_id_str = m.group(1), m.group(2) or "00"
        if not (doc_id and len(date_str) == 8 and date_str.isdigit()):
            continue

        year, month, day = int(date_str[:4]), int(date_str[4:6]), int(date_str[6:8])
        date_obj = datetime(year, month, day)
        display_name = f"{day:02d}/{month:02d}/{year} - {doc_id}.{pdf_id_str}"
        options.append(
            {
                "display_name": display_name,
                "filename": filename,
                "filepath": filepath,
                "doc_id": doc_id,
                "pdf_id": pdf_id_str,
                "date": date_obj,
            }
        )

    # Sort options by date (oldest to newest)
    options.sort(key=lambda x: x["date"])
    return options


def get_pdf_url(df_convocations, document_id_str, pdf_id_str):
    """
    Retrieves the PDF URL from the convocations dataframe.
    """
    pdf_idx = int(pdf_id_str)
    seduta_uri = load_sitting_namer().seduta_uri(document_id_str)

    filtered_df = df_convocations[df_convocations["seduta_uri"] == seduta_uri]
    if filtered_df.empty:
        return None
    pdf_links_list = str(filtered_df.iloc[0]["seduta_url"]).split("|")
    return pdf_links_list[pdf_idx].strip() if pdf_idx < len(pdf_links_list) else None


def display_pdf_from_url_iframe(pdf_url):
    """
    Fetches a PDF from a URL and displays it in an iframe.
    """
    pdf_display = f'<embed src="{pdf_url}" width="100%" height="{PDF_VIEW_HEIGHT}" type="application/pdf">'
    st.markdown(pdf_display, unsafe_allow_html=True)


def format_transcription_entry(entry):
    """Formats a single transcription entry into markdown."""
    content = entry.get("content", "")
    speaker = entry.get("speaker", "none")
    text_type = entry.get("type", "text")
    speaker_uri = entry.get("speaker_uri", "none")

    prefix = ""
    if speaker not in ["none", "unknown"]:
        if speaker_uri and speaker_uri[0] != "none":
            prefix = (
                f"**[{speaker.strip()}]({speaker_uri[0]})**"
                if len(speaker_uri) == 1
                else f"**{speaker.strip()}**"
            )
        else:
            prefix = f"*{speaker.strip()}*"

    if text_type in ["note", "footnote"]:
        return f"{prefix} _{content}_"
    if text_type in ["page-header", "section-header"]:
        return f"#### {prefix}{content}"
    # 'text' and any other type
    return f"{prefix} {content}"


# --- Streamlit App Layout ---
st.set_page_config(layout="wide")
st.title("🇮🇹 Italian Parliamentary Speeches")

df_convocations = load_convocations_data()
doc_options_data = get_document_options()

# Create a mapping from display name to the full option dictionary
options_dict = {opt["display_name"]: opt for opt in doc_options_data}

# Selector for documents
selected_display_name = st.selectbox(
    "Select Document:",
    options=[opt["display_name"] for opt in doc_options_data],
    index=None,
    placeholder="Select a document...",
    label_visibility="collapsed",
)

if selected_display_name is not None:
    selected_option = options_dict[selected_display_name]

    st.markdown("---")  # Separator

    # --- Layout with columns ---
    col_transcription, col_pdf = st.columns(2)

    # --- Transcription Column (Left) ---
    with col_transcription:
        st.subheader("📜 Transcription")
        with open(selected_option["filepath"], "r", encoding="utf-8") as f:
            transcription_data = json.load(f)

        # Use st.container with a fixed height for scrollability
        with st.container(height=PDF_VIEW_HEIGHT):  # Match PDF view height
            if isinstance(transcription_data, list):
                for entry in transcription_data:
                    st.markdown(
                        format_transcription_entry(entry),
                        unsafe_allow_html=True,
                    )

    # --- Source Column (Right) ---
    with col_pdf:
        source_urls = []
        if isinstance(transcription_data, list):
            for entry in transcription_data:
                url = entry.get("source_url")
                if url and url not in source_urls:
                    source_urls.append(url)
        if source_urls:
            # Legislatures XIII-XIX come from HTML reports (html_main.py).
            st.subheader("🌐 HTML Source")
            for url in source_urls:
                st.markdown(f"- [{url}]({url})")
        else:
            st.subheader("📄 PDF Document")
            pdf_url = get_pdf_url(
                df_convocations, selected_option["doc_id"], selected_option["pdf_id"]
            )
            if pdf_url:
                display_pdf_from_url_iframe(pdf_url)
            else:
                st.info("No PDF link found for this document.")
