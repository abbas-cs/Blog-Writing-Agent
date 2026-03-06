import streamlit as st
import nbformat
from nbconvert import PythonExporter
from pathlib import Path
import time
import html
import json
from io import BytesIO

st.set_page_config(page_title="Blog Writing Agent", layout="wide")


def load_notebook_namespace(nb_path: str = "main.ipynb") -> dict:
	"""Convert the notebook to python and exec it in a fresh namespace.

	Returns the namespace dict containing functions like `router`,
	`research_node`, `orchestrator`, `fanout`, `worker_node`, `reducer`.
	"""
	p = Path(nb_path)
	if not p.exists():
		raise FileNotFoundError(f"Notebook not found: {nb_path}")

	nb = nbformat.read(p, as_version=4)
	exporter = PythonExporter()
	source, _ = exporter.from_notebook_node(nb)

	ns: dict = {}
	# Execute the converted source. This will import and build the workflow
	exec(source, ns)
	return ns


def sanitize_topic(t: str) -> str:
	return t.strip()


def generate_pdf_from_markdown(md: str) -> bytes:
	"""Try to generate a simple PDF from markdown by rendering as plain text.

	This uses ReportLab if available, otherwise raises ImportError.
	"""
	try:
		from reportlab.lib.pagesizes import letter
		from reportlab.pdfgen import canvas
	except Exception as e:
		raise

	buf = BytesIO()
	c = canvas.Canvas(buf, pagesize=letter)
	width, height = letter
	margin = 72
	y = height - margin
	line_h = 12
	# write markdown as plain text, simple wrapping
	for raw_line in md.splitlines():
		line = raw_line
		if not line:
			y -= line_h
			if y < margin:
				c.showPage()
				y = height - margin
			continue
		# naive wrap
		while len(line) > 90:
			c.drawString(margin, y, line[:90])
			line = line[90:]
			y -= line_h
			if y < margin:
				c.showPage()
				y = height - margin
		c.drawString(margin, y, line)
		y -= line_h
		if y < margin:
			c.showPage()
			y = height - margin

	c.save()
	buf.seek(0)
	return buf.read()


def main():
	st.sidebar.title("Blog Writing Agent")
	topic = st.sidebar.text_input("Topic", value="State of Multimodal Large Language Models (LLMs) in 2026")
	generate = st.sidebar.button("Generate")
	reset = st.sidebar.button("Reset")

	# load notebook namespace lazily
	if "ns_loaded" not in st.session_state:
		st.session_state.ns_loaded = False
		st.session_state.ns = {}

	if reset:
		for k in list(st.session_state.keys()):
			if k.startswith("_"):
				continue
			st.session_state.pop(k, None)
		# Streamlit may not expose experimental_rerun in this version.
		# Return from main() to stop the current run and let the app redraw.
		return

	if not st.session_state.ns_loaded:
		with st.spinner("Loading workflow from notebook..."):
			try:
				ns = load_notebook_namespace("main.ipynb")
				st.session_state.ns = ns
				st.session_state.ns_loaded = True
			except Exception as e:
				st.sidebar.error(f"Failed to load notebook: {e}")
				return

	ns = st.session_state.ns

	# placeholders
	header_col1, header_col2 = st.columns([0.85, 0.15])
	with header_col1:
		st.title("Blog Writing Agent")
	with header_col2:
		# placeholder for copy/download icons
		st.write("")

	# Sidebar status placeholder for per-node progress
	status_placeholder = st.sidebar.empty()
	progress_place = st.empty()
	output_place = st.empty()

	def render_node_status(node_names: list, completed: list, current: str | None):
		lines = []
		for n in node_names:
			if n in completed:
				lines.append(f"- 🟢 **{n}**")
			elif current and n == current:
				lines.append(f"- 🔴 **{n} (in progress)**")
			else:
				lines.append(f"- ⚪ {n}")
		status_placeholder.markdown("\n".join(lines))

	def update_progress(completed: list, current: str | None, extra_nodes: list | None = None):
		base_nodes = ["router", "research", "orchestrator", "fanout"]
		nodes = base_nodes.copy()
		if extra_nodes:
			nodes.extend(extra_nodes)
		nodes.append("reducer")
		render_node_status(nodes, completed, current)

	def extract_payload(send_obj):
		"""Safely extract payload from a Send-like object or fallback structures."""
		# Common attribute used by langgraph Send
		if hasattr(send_obj, "payload"):
			return getattr(send_obj, "payload")
		# dict-like
		if isinstance(send_obj, dict):
			return send_obj.get("payload") or send_obj
		# tuple/list-like
		if isinstance(send_obj, (list, tuple)):
			return send_obj[1] if len(send_obj) > 1 else {}
		# try common attributes
		for attr in ("value", "data", "args", "kwargs"):
			val = getattr(send_obj, attr, None)
			if val:
				return val
		# try to iterate
		try:
			items = list(iter(send_obj))
			if len(items) > 1:
				return items[1]
		except Exception:
			pass
		return {}

	if generate:
		topic_clean = sanitize_topic(topic)
		st.session_state.topic = topic_clean
		st.session_state.running = True
		st.session_state.completed = []
		st.session_state.current = None

		initial_state = {
			"topic": topic_clean,
			"mode": "",
			"needs_research": False,
			"queries": [],
			"evidence": [],
			"plan": None,
			"sections": [],
			"final": "",
		}

		workflow = ns.get("workflow")
		run_helper = ns.get("run")

		try:
			with st.spinner("Running workflow — this may call LLM APIs..."):
				if workflow is not None:
					result = workflow.invoke(initial_state)
				elif run_helper is not None:
					result = run_helper(topic_clean)
				else:
					raise RuntimeError("No `workflow` or `run` found in notebook namespace")

			final_md = result.get("final") if isinstance(result, dict) else (result if isinstance(result, str) else "")

			st.session_state.running = False
			st.session_state.final_md = final_md
			st.session_state.completed = ["workflow"]

		except Exception as e:
			st.session_state.running = False
			st.error(f"Workflow failed: {e}")
			st.session_state.final_md = ""

	# While running, show an informational hint
	if st.session_state.get("running"):
		progress_place.info("Workflow running — this may take a while.")

	# When final_md present, show it and provide actions (top-right)
	if st.session_state.get("final_md"):
		final_md = st.session_state.final_md
		header_col1, header_col2 = st.columns([0.85, 0.15])
		with header_col1:
			st.markdown("&nbsp;")
		with header_col2:
			# Copy button via JS — use json to safely embed the markdown string
			copy_html = f"""
			<div style='display:flex;flex-direction:column;align-items:flex-end;gap:8px;'>
			  <button id='copy-btn' style='padding:6px 10px;border-radius:6px;border:none;background:#4CAF50;color:white;cursor:pointer;'>📋 Copy</button>
			</div>
			<script>
			const btn = document.getElementById('copy-btn');
			btn.onclick = async () => {{
				const text = {json.dumps(final_md)};
				await navigator.clipboard.writeText(text);
				btn.innerText = '✔ Copied';
			}}
			</script>
			"""
			st.components.v1.html(copy_html, height=60)

			# download PDF / MD
			try:
				pdf_bytes = generate_pdf_from_markdown(final_md)
				st.download_button("⬇️ Download PDF", data=pdf_bytes, file_name="blog.pdf", mime="application/pdf")
			except Exception:
				st.download_button("⬇️ Download MD", data=final_md.encode("utf-8"), file_name="blog.md", mime="text/markdown")

		output_place.markdown(final_md, unsafe_allow_html=True)


if __name__ == "__main__":
	main()

