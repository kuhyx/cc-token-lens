"""cc_strip_proxy: TOOL_SPECS for the file tools (Read, Edit), plus the DROP/KEEP markers.
Format: see cc_strip_specs.py, which merges these into TOOL_SPECS."""

import re


DROP = object()  # remove the parameter's description (the parameter itself stays)


KEEP = object()  # known text, deliberately sent as it is (not reported)


FILE_SPECS = {
    "Read": {
        "lines": {
            "Reads a file from the local filesystem.": "Reads a local file.",
            # the file_path parameter says it
            "- `file_path` must be an absolute path.": "",
            "- When you already know which part of the file you need, only read that part. This can "
            "be important for larger files.":
                "- If you know which part you need, read only that part (offset/limit).",
            # line numbers start at 1 also tells the model how `offset` counts (checked: 1 = first line)
            "- Results are returned using cat -n format, with line numbers starting at 1":
                "- Output is cat -n format (line numbers start at 1).",
            # PDF range examples and the 20-page max are in the `pages` parameter
            "- Reads images (PNG, JPG, …) and presents them visually. Reads PDFs via the `pages` "
            "parameter (e.g. \"1-5\", max 20 pages/request; required for PDFs over 10 pages). Reads "
            "Jupyter notebooks (.ipynb) as cells with outputs.":
                "- Images (PNG, JPG, …) are shown visually; Jupyter notebooks (.ipynb) return cells "
                "with outputs; PDFs over 10 pages require `pages`.",
            # newer wording of the same line ("not needed up to 10 pages" = required over 10)
            "- Reads images (PNG, JPG, …) and presents them visually. Reads PDFs via the `pages` "
            "parameter (e.g. \"1-5\", max 20 pages/request; not needed up to 10 pages). Reads "
            "Jupyter notebooks (.ipynb) as cells with outputs.":
                "- Images (PNG, JPG, …) are shown visually; Jupyter notebooks (.ipynb) return cells "
                "with outputs; PDFs over 10 pages require `pages`.",
            # a missing file giving an error is obvious; what helps is: no directories, empty is not a failure
            "- Reading a directory, a missing file, or an empty file returns an error or system "
            "reminder rather than content.":
                "- Directories can't be read (use ls); an empty file returns a notice instead of content.",
            # name only the edit tools this request has (Write is often denied/deferred)
            "- Do NOT re-read a file you just edited to verify — Edit/Write would have errored if the "
            "change failed, and the harness tracks file state for you.":
                lambda ctx: "- Don't re-read a file to verify an edit: "
                + ("Edit/Write error" if "Write" in ctx["names"] else "Edit errors")
                + " if it fails, and the file stays tracked for further edits.",
        },
        "line_res": [
            (re.compile(r"- By default, returns up to ([\d,]+) tokens a call, however many lines that is\. A longer file "
                        r"comes as its first page, or as an error that says how to read it\."),
             lambda m, ctx: f"- Returns up to {m.group(1)} tokens a call by default; a longer file comes as its first "
             "page or an error saying how to read it."),
            (re.compile(r"- Reads up to (\d+) lines by default\."),
             lambda m, ctx: f"- Returns the first {m.group(1)} lines by default."),
        ],
        "params": {
            "file_path": {"The absolute path to the file to read": "Absolute path to the file."},
            # "Only provide if the file is too large" contradicted the read-only-what-you-need line
            "offset": {
                "The line number to start reading from. Only provide if the file is too large to read at once":
                    "Line number to start from (1 = first line).",
            },
            "limit": {
                "The number of lines to read. Only provide if the file is too large to read at once.":
                    "Max lines to read.",
            },
            "pages": {
                "Page range for PDF files (e.g., \"1-5\", \"3\", \"10-20\"). Only applicable to PDF files. "
                "Maximum 20 pages per request.":
                    "PDF page range, e.g. \"1-5\" or \"3\". Max 20 pages per call.",
            },
            "allow_large": {
                "Set to true to read a text file, or a line range of one, that is over the usual size "
                "limits, up to what still fits in your context. Only use this when you genuinely need all "
                "of it or the user asked for the whole file; otherwise read it in parts with offset and "
                "limit, or search it.":
                    "Bypass the size limit for a text file or line range (still capped by remaining "
                    "context). Use only if you need all of it or the user asked; otherwise page with "
                    "offset/limit or search.",
            },
        },
    },
    "Edit": {
        "lines": {
            "Performs exact string replacement in a file.": KEEP,  # already minimal
            "- You must Read the file in this conversation before editing, or the call will fail.":
                "- Read the file in this conversation first, or the edit fails.",
            # replace_all is folded in here, so its own line and parameter description go
            "- `old_string` must match the file exactly, including indentation, and be unique — the "
            "edit fails otherwise. Strip the Read line prefix (line number + tab) before matching.":
                "- The edit fails unless `old_string` matches exactly (including indentation) and is "
                "unique (`replace_all` replaces every occurrence instead). Strip the Read line prefix "
                "(line number + tab).",
            "- `replace_all: true` replaces every occurrence instead.": "",
        },
        "params": {
            "file_path": {"The absolute path to the file to modify": "Absolute path to the file."},
            "old_string": {"The text to replace": DROP},  # the name says it
            "new_string": {
                "The text to replace it with (must be different from old_string)":
                    "Must differ from old_string.",
            },
            # covered by the description line; "default": false stays in the schema
            "replace_all": {"Replace all occurrences of old_string (default false)": DROP},
        },
    },
}
