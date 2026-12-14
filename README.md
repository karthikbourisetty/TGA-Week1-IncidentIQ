# IncidentIQ - AI Incident Analyzer

IncidentIQ is a local Streamlit app for reviewing incident trends, recovery times, and recorded causes. Upload an Excel workbook (.xlsx) or a CSV to start. The incident summary, dashboard charts, and exports work without an API key.

- **Upload** validates an Excel workbook or CSV and shows the rows that need fixing.
- **AI Insights** summarizes the current selection in bullet points. Select **Generate AI insights** to choose a focus with AI.
- **Dashboard** shows total tickets, P1–P4 counts, weekly volume, incidents by application, and filtered downloads.
- **AI Chat** answers questions about the filtered incidents and shows how many rows contributed to each answer.

## Setup and launch on macOS

Clone the repository and open it in VS Code. If you already have the project files, run the setup commands from the folder containing `app.py`.

```zsh
git clone https://github.com/karthikbourisetty/TGA-Week1-IncidentIQ.git
cd TGA-Week1-IncidentIQ
```

Create the virtual environment with Python 3.12 and uv, then start the local app.

```zsh
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501
```

If you have Python 3.12 on your PATH and use pip, you can create the environment with `python3.12 -m venv .venv` and install dependencies after activation with `python -m pip install -r requirements.txt`.

Open [IncidentIQ on localhost](http://127.0.0.1:8501). Press **Ctrl+C** in the terminal to stop it. Choose **Light**, **Dark**, or **System** under **Theme** in the upper-right app menu (⋮).

## Enable AI features

Create a `.env` file beside `app.py` and add `OPENROUTER_API_KEY=your_key_here`. Replace the placeholder in your editor. Git ignores this file. If the key is absent from the server environment, IncidentIQ loads it on the first request from **Generate AI insights** or **AI Chat**. Restart Streamlit after changing a key it has already loaded.

You can also set the key for the current shell. Stop the app if it is running and enter your key at the hidden prompt in the VS Code zsh terminal.

```zsh
read -rs 'OPENROUTER_API_KEY?OpenRouter API key (hidden): '
printf '\n'
export OPENROUTER_API_KEY
python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501
```

Keep the key out of source files, terminal commands, and chat. Run `unset OPENROUTER_API_KEY` when you are done.

Select **Generate AI insights** to let the AI service choose the focus of the summary in **AI Insights**. Open **AI Chat** to ask a specific question. Requests include a generic summary prompt or your question, along with fixed analytics tool definitions. IncidentIQ keeps ticket rows, dashboard filters, and analytics results local. Avoid putting sensitive information in chat questions. Python validates the selected tool and arguments, computes the results, and formats the answer. The AI Insights tab keeps a local summary if the request fails.

## Data and filters

Use **Upload** to select a UTF-8 CSV or an Excel workbook (.xlsx). Put the headers in the first row of the first worksheet for Excel. You can upload the supplied `synthetic_production_incidents.csv` for the walkthrough. The file needs these columns.

```text
incident_id,date,application,severity,root_cause,recovery_minutes
```

Use a unique incident ID per row, dates in YYYY-MM-DD format or Excel date cells, P1 through P4 priority values, and finite non-negative recovery minutes. You can name the priority column `severity` or `priority`. Fill in the application and root cause. Every occurrence of a duplicate ID is rejected. Rejections show the starting line in the original file, with the header on line 1.

The Dashboard starts with **All dates**. The 1-, 2-, and 3-month presets count backward from the latest incident date in the upload. Choose **Custom** to set both endpoints manually. The date filter is inclusive. Clearing an application or priority filter selects zero incidents. Insights, priority counts, charts, chat, and exports use the same selection. Changing the upload or the filters starts a new chat. Ask each question with enough detail to stand on its own.

## Two-minute walkthrough

- **0:00–0:25** Upload `synthetic_production_incidents.csv`. Show that all 48 rows passed validation.
- **0:25–0:55** Open **Dashboard**. Switch the timeline to **Last 1 month**, then back to **All dates**. Hover over the week beginning November 9 to see its 10 incidents.
- **0:55–1:20** Select Kafka. Show the seven tickets and their priority counts. Open **AI Insights** to see the 56.14-minute average recovery, then click **Generate AI insights**.
- **1:20–1:45** With your key set, open **AI Chat** and ask **“What was Kafka’s MTTR?”** Explain that the model chooses an analytics tool, while Python calculates the answer locally.
- **1:45–2:00** Return to **Dashboard** and download the CSV or Markdown report to show that the export follows the Kafka filter.

## Run tests

Run the suite from the project directory with the virtual environment active.

```zsh
python -m unittest discover -s tests -v
```

The suite checks the original sample, CSV and Excel validation, dashboard filters, exports, AI insights, and AI Chat. OpenRouter is mocked.

## Project files

- `app.py` renders the Streamlit dashboard and passes filtered rows to the analytics, question, and download controls.
- `analytics.py` validates Excel and CSV uploads and computes metrics, insights, and reports.
- `routing.py` handles question matching, model tool selection, argument validation, and fallback.
