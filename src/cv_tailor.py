from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

from .llm import OpenRouterClient
from .models import CompiledCV, FitEvaluation, JobPosting, TailoredCVContent


LATEX_SPECIAL_CHARS = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def escape_latex(text: str) -> str:
    """Escape user/LLM text safely for LaTeX without breaking punctuation."""
    cleaned = text.replace("\r\n", " ").replace("\n", " ").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    out: list[str] = []
    for ch in cleaned:
        out.append(LATEX_SPECIAL_CHARS.get(ch, ch))
    return "".join(out)


def slugify(text: str, max_len: int = 36) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_")
    return (slug[:max_len] or "item").strip("_")


TAILOR_SYSTEM_PROMPT = """You are an expert technical recruiter and resume writer crafting a 1-page AI/ML Engineer CV tailored to a specific job description.

STRICT RULES (NEVER VIOLATE):
1. ZERO FABRICATION: Every bullet and skill MUST come strictly from the candidate's VERIFIED PROFILE. Never invent companies, titles, metrics, degrees, or technologies not listed in the verified profile.
2. PLAIN ENGLISH OVER JARGON (HeadlessHeadhunter style): Write clear, crisp, recruiter-readable sentences showing WHAT the system does, WHO uses it, and WHAT impact it achieved, naturally weaving in recognizable tech stack names (Python, FastAPI, LangChain, Azure, Google Gemini, Docker, Kubernetes, etc.). Avoid overly dense academic or obscure internal jargon.
3. STRICT 1-PAGE BUDGET: Keep every bullet concise (18-32 words max) so the compiled A4 PDF always fits cleanly on ONE page:
   - Keep at most the number of bullets present in each verified_experience entry (3-4 for most recent roles, 2 for earlier roles and projects).
4. REORDER & EMPHASIZE: Put the most JD-relevant verified work and skills first within each role and skill category.
5. Language: Write the CV in English unless the job posting explicitly requires an Italian CV (and even then keep standard tech terms in English).

Return strictly valid JSON with this exact schema:
{
  "headline": "Short tailored role title (e.g., AI / Machine Learning Engineer)",
  "experience": [
    {"id": "<exact experience id from verified_experience>", "bullets": ["...", "..."]}
  ],
  "project_bullets": ["...", "..."],
  "skills": {
    "Languages": ["..."],
    "AI & ML": ["..."],
    "Web & Data": ["..."],
    "Cloud & Tools": ["..."]
  },
  "cover_note": "Concise 3-4 sentence tailored application pitch in plain English."
}"""


def render_cv_latex(
    profile: dict[str, Any],
    content: TailoredCVContent,
    *,
    compact: bool = False,
) -> str:
    ident = profile["identity"]
    edu = profile["education"]
    proj = profile["verified_projects"][0]

    margin_x = "0.52in" if compact else "0.55in"
    margin_y = "0.46in" if compact else "0.55in"
    font_size = "9.2" if compact else "9.55"
    leading = "11.6" if compact else "12.3"
    sec_before = "9.5pt" if compact else "11.5pt"
    role_gap = "6pt" if compact else "8pt"
    item_sep = "2.2pt" if compact else "3pt"

    bullets_by_id = {item.id: item.bullets for item in content.experience}

    exp_blocks: list[str] = []
    for idx, exp in enumerate(profile["verified_experience"]):
        eid = exp["id"]
        chosen_bullets = bullets_by_id.get(eid) or exp["facts"]
        bullet_lines = "\n".join(
            f"    \\item {escape_latex(b)}" for b in chosen_bullets if b.strip()
        )
        block = (
            f"\\roleheader{{{escape_latex(exp['role'])}}}"
            f"{{{escape_latex(exp['company'])}}}"
            f"{{{exp['dates']}}}"
            f"{{{escape_latex(exp.get('location', ''))}}}\n"
            f"\\begin{{itemize}}[leftmargin=1.15em,nosep,topsep=0pt,itemsep={item_sep}]\n"
            f"{bullet_lines}\n"
            f"\\end{{itemize}}"
        )
        if idx < len(profile["verified_experience"]) - 1:
            block += f"\n\\vspace{{{role_gap}}}"
        exp_blocks.append(block)

    proj_bullets = content.project_bullets or proj["facts"]
    proj_bullet_lines = "\n".join(
        f"    \\item {escape_latex(b)}" for b in proj_bullets if b.strip()
    )

    # Filter skills strictly against verified skills vocabulary to block hallucinations
    verified_flat = {
        s.lower()
        for group in profile.get("verified_skills", {}).values()
        for s in group
    }
    skill_lines: list[str] = []
    for cat_name in ["Languages", "AI & ML", "Web & Data", "Cloud & Tools"]:
        proposed = content.skills.get(cat_name) or profile["verified_skills"].get(cat_name, [])
        safe_items = [s for s in proposed if s.lower() in verified_flat]
        if not safe_items:
            safe_items = profile["verified_skills"].get(cat_name, [])
        joined = ", ".join(escape_latex(s) for s in safe_items)
        skill_lines.append(f"\\textbf{{{escape_latex(cat_name)}:}} {joined}")
    skills_block = " \\\\[2pt]\n".join(skill_lines)

    return f"""\\documentclass[10pt,a4paper]{{article}}
\\usepackage[utf8]{{inputenc}}
\\usepackage[T1]{{fontenc}}
\\usepackage{{tgheros}}
\\renewcommand*\\familydefault{{\\sfdefault}}
\\usepackage[left={margin_x},right={margin_x},top={margin_y},bottom={margin_y}]{{geometry}}
\\usepackage{{enumitem}}
\\usepackage{{titlesec}}
\\usepackage{{xcolor}}
\\usepackage[hidelinks]{{hyperref}}

\\definecolor{{accent}}{{RGB}}{{24, 58, 99}}
\\definecolor{{muted}}{{RGB}}{{85, 92, 102}}
\\definecolor{{rulegray}}{{RGB}}{{198, 205, 214}}

\\setlength{{\\parindent}}{{0pt}}
\\setlength{{\\parskip}}{{0pt}}
\\hyphenpenalty=10000
\\exhyphenpenalty=10000
\\emergencystretch=1.5em

\\titleformat{{\\section}}
  {{\\fontsize{{10.2}}{{12}}\\selectfont\\bfseries\\color{{accent}}}}
  {{}}{{0em}}{{}}[\\vspace{{1.5pt}}{{\\color{{rulegray}}\\titlerule[0.6pt]}}]
\\titlespacing*{{\\section}}{{0pt}}{{{sec_before}}}{{6pt}}

\\newcommand{{\\roleheader}}[4]{{%
  \\noindent\\textbf{{#1}} \\textbar{{}} \\textbf{{#2}} \\hfill \\textbf{{#3}}%
  \\if\\relax\\detokenize{{#4}}\\relax
    \\par\\vspace{{2.5pt}}%
  \\else
    \\\\[-0.5pt]\\noindent{{\\footnotesize\\color{{muted}}\\textit{{#4}}}}\\par\\vspace{{2.5pt}}%
  \\fi
}}

\\newcommand{{\\projectheader}}[3]{{%
  \\noindent\\textbf{{#1}} --- \\textit{{#2}} \\hfill {{\\footnotesize\\color{{accent}}#3}}\\par
  \\vspace{{2.5pt}}%
}}

\\begin{{document}}
\\pagestyle{{empty}}
\\fontsize{{{font_size}}}{{{leading}}}\\selectfont

\\begin{{center}}
    {{\\LARGE \\textbf{{{escape_latex(ident['full_name'])}}}}} \\\\[2.5pt]
    {{\\normalsize\\color{{accent}}\\textbf{{{escape_latex(content.headline)}}}}} \\\\[3.5pt]
    {{\\footnotesize\\color{{muted}}
      {escape_latex(ident['location_display'])} \\;\\textbar{{}}\\;
      {escape_latex(ident['phone_full'])} \\;\\textbar{{}}\\;
      \\href{{mailto:{ident['email']}}}{{{escape_latex(ident['email'])}}} \\;\\textbar{{}}\\;
      \\href{{{ident['linkedin_url']}}}{{{escape_latex(ident['linkedin_display'])}}} \\;\\textbar{{}}\\;
      \\href{{{ident['github_url']}}}{{{escape_latex(ident['github_display'])}}}
    }}
\\end{{center}}
\\vspace{{-2pt}}

\\section*{{WORK EXPERIENCE}}

{"\n\n".join(exp_blocks)}

\\section*{{SELECTED PROJECT}}

\\projectheader{{{escape_latex(proj['name'])}}}{{{escape_latex(proj['subtitle'])}}}{{\\href{{{proj['url']}}}{{{escape_latex(proj['url_display'])}}}}}
\\begin{{itemize}}[leftmargin=1.15em,nosep,topsep=0pt,itemsep={item_sep}]
{proj_bullet_lines}
\\end{{itemize}}

\\section*{{EDUCATION}}

\\noindent\\textbf{{{escape_latex(edu['institution'])}}} --- \\textit{{{escape_latex(edu['degree'])}}} \\hfill {{\\footnotesize\\color{{muted}}\\textit{{{escape_latex(edu['location'])}}}}} \\\\[2pt]
{{\\footnotesize\\color{{muted}}Coursework: {escape_latex(edu['coursework'])}}}

\\section*{{TECHNICAL SKILLS}}

\\noindent
{skills_block}

\\end{{document}}
"""


def compile_latex_to_pdf(tex_path: Path) -> tuple[Path | None, int]:
    """Compile .tex with pdflatex (2 passes) and return (pdf_path, page_count)."""
    out_dir = tex_path.parent
    cmd = [
        "pdflatex",
        "-interaction=nonstopmode",
        "-halt-on-error",
        f"-output-directory={out_dir}",
        str(tex_path),
    ]
    for _ in range(2):
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        if res.returncode != 0:
            return None, 0

    pdf_path = tex_path.with_suffix(".pdf")
    if not pdf_path.exists():
        return None, 0

    pages = get_pdf_page_count(pdf_path)
    return pdf_path, pages


def get_pdf_page_count(pdf_path: Path) -> int:
    res = subprocess.run(
        ["pdfinfo", str(pdf_path)], capture_output=True, text=True, timeout=15
    )
    if res.returncode == 0:
        for line in res.stdout.splitlines():
            if line.startswith("Pages:"):
                try:
                    return int(line.split(":", 1)[1].strip())
                except ValueError:
                    pass
    return 1


class CVTailor:
    def __init__(
        self,
        llm: OpenRouterClient,
        profile: dict[str, Any],
        base_cv_pdf: Path,
        outputs_dir: Path,
    ):
        self.llm = llm
        self.profile = profile
        self.base_cv_pdf = base_cv_pdf
        self.outputs_dir = outputs_dir

    def tailor_and_compile(
        self,
        job: JobPosting,
        evaluation: FitEvaluation,
        subdir: str = "tailored_cvs",
    ) -> CompiledCV:
        day_str = date.today().isoformat()
        cand_slug = slugify(str(self.profile.get("identity", {}).get("full_name", "Candidate")), 26)
        base_name = f"CV_{cand_slug}_{slugify(job.company, 22)}_{slugify(job.title, 22)}"
        target_dir = self.outputs_dir / subdir / f"{day_str}_{slugify(job.company, 20)}_{job.job_id}"
        target_dir.mkdir(parents=True, exist_ok=True)
        tex_path = target_dir / f"{base_name}.tex"

        verified_payload = {
            "identity": self.profile["identity"],
            "verified_experience": self.profile["verified_experience"],
            "verified_projects": self.profile["verified_projects"],
            "verified_skills": self.profile["verified_skills"],
            "languages": self.profile.get("languages", []),
        }
        user_prompt = (
            "VERIFIED CANDIDATE PROFILE:\n"
            f"{json.dumps(verified_payload, ensure_ascii=False, indent=2)}\n\n"
            "JOB POSTING:\n"
            f"Title: {job.title}\n"
            f"Company: {job.company}\n"
            f"Location: {job.location}\n"
            f"Tailoring Angle: {evaluation.tailoring_angle}\n"
            f"Matched Skills: {', '.join(evaluation.matched_skills)}\n"
            f"Description:\n{job.description[:6000]}"
        )

        try:
            raw = self.llm.chat_json(
                TAILOR_SYSTEM_PROMPT,
                user_prompt,
                use_fast=False,
                temperature=0.25,
                max_tokens=2200,
            )
            content = TailoredCVContent.model_validate(raw)
        except Exception:
            return self._fallback_cv(target_dir, base_name, "")

        for compact in (False, True):
            tex_source = render_cv_latex(self.profile, content, compact=compact)
            tex_path.write_text(tex_source, encoding="utf-8")
            pdf_path, pages = compile_latex_to_pdf(tex_path)
            if pdf_path and pages == 1:
                for ext in (".aux", ".log", ".out"):
                    aux = tex_path.with_suffix(ext)
                    if aux.exists():
                        aux.unlink()
                return CompiledCV(
                    pdf_path=str(pdf_path),
                    tex_path=str(tex_path),
                    used_fallback=False,
                    page_count=1,
                    cover_note=content.cover_note,
                )

        return self._fallback_cv(target_dir, base_name, content.cover_note)

    def use_default_cv(
        self,
        job: JobPosting,
        evaluation: FitEvaluation,
        subdir: str = "easy_apply",
        default_filename: str = "base_cv.pdf",
    ) -> CompiledCV:
        """Fast path for closely related AI/ML roles: reuse the polished base CV PDF directly
        (zero LLM or pdflatex latency)."""
        day_str = date.today().isoformat()
        target_dir = self.outputs_dir / subdir / f"{day_str}_{slugify(job.company, 20)}_{job.job_id}"
        target_dir.mkdir(parents=True, exist_ok=True)
        out_pdf = target_dir / default_filename
        shutil.copy2(self.base_cv_pdf, out_pdf)
        return CompiledCV(
            pdf_path=str(out_pdf),
            tex_path="",
            used_fallback=False,
            page_count=1,
            cover_note=evaluation.summary,
        )

    def _fallback_cv(self, target_dir: Path, base_name: str, cover_note: str) -> CompiledCV:
        fallback_pdf = target_dir / f"{base_name}.pdf"
        shutil.copy2(self.base_cv_pdf, fallback_pdf)
        return CompiledCV(
            pdf_path=str(fallback_pdf),
            tex_path="",
            used_fallback=True,
            page_count=1,
            cover_note=cover_note,
        )

    def save_external_packet(
        self,
        job: JobPosting,
        evaluation: FitEvaluation,
        compiled: CompiledCV,
    ) -> Path:
        folder = Path(compiled.pdf_path).parent
        packet_path = folder / "packet.md"
        lines = [
            f"# External Application Packet — {job.title} @ {job.company}",
            "",
            f"- **Fit Score:** {evaluation.fit_score}/100",
            f"- **Location:** {job.location}",
            f"- **LinkedIn URL:** {job.url}",
            f"- **External Apply URL:** {job.external_apply_url or '(open LinkedIn URL and click Apply)'}",
            f"- **Tailored CV PDF:** `{compiled.pdf_path}`",
            f"- **Matched Skills:** {', '.join(evaluation.matched_skills)}",
            f"- **Missing / Watchouts:** {', '.join(evaluation.missing_skills) or 'None'}",
            "",
            "## Fit Summary",
            evaluation.summary,
            "",
            "## Tailored Application Pitch / Cover Note",
            compiled.cover_note or "(No cover note generated)",
            "",
            "## Job Description Snapshot",
            job.description[:4000],
        ]
        packet_path.write_text("\n".join(lines), encoding="utf-8")
        return packet_path
