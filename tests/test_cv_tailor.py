from pathlib import Path

from src.config import load_config
from src.cv_tailor import compile_latex_to_pdf, escape_latex, render_cv_latex
from src.models import RoleBullets, TailoredCVContent


def test_escape_latex_special_chars():
    s = "100% Python & C# $50k foo_bar {x} ~ ^ \\"
    escaped = escape_latex(s)
    assert r"\%" in escaped
    assert r"\&" in escaped
    assert r"\#" in escaped
    assert r"\$" in escaped
    assert r"\_" in escaped
    assert r"\{" in escaped and r"\}" in escaped
    assert r"\textasciitilde{}" in escaped
    assert r"\textasciicircum{}" in escaped
    assert r"\textbackslash{}" in escaped


def test_render_blocks_hallucinated_skills_and_compiles_one_page(tmp_path: Path):
    cfg = load_config()
    content = TailoredCVContent(
        headline="AI & Machine Learning Engineer",
        experience=[
            RoleBullets(
                id=cfg.profile["verified_experience"][0]["id"],
                bullets=[
                    "Built AI marketing tools in Python (FastAPI) and React turning property photos and floor plans into enhanced images, furnished layouts, and video walkthroughs with Google Gemini.",
                    "Developed secure backend APIs in Laravel and Python connecting an AI support assistant to live agency accounts and embedded a live chat widget.",
                    "Delivered web and backend features (Vue/Nuxt, Laravel, MySQL, Stripe) for subscriptions, promo codes, credit wallets, and automated PDF brochures on Docker & Kubernetes.",
                    "Built an analytics dashboard (Node.js, SQLite), added Playwright e2e tests, and automated client emails and Facebook API lead capture generating 20+ leads monthly.",
                ],
            ),
            RoleBullets(
                id=cfg.profile["verified_experience"][1]["id"],
                bullets=[
                    "Built automated Microsoft Azure data pipelines in Python and LLMs processing 50GB of unstructured documents monthly at 98% accuracy.",
                    "Launched a multimodal LangChain RAG assistant across web and mobile apps, speeding up query resolution by 40%.",
                    "Maintained PHP and JavaScript backends integrating three external AI providers while reporting progress to stakeholders.",
                ],
            ),
            RoleBullets(
                id="draft",
                bullets=[
                    "Collaborated with a 10-person team building Python software for real-time autonomous drone navigation.",
                    "Improved flight path planning with reinforcement learning, cutting obstacle-avoidance reaction time by 1.5 seconds.",
                ],
            ),
            RoleBullets(
                id="tap",
                bullets=[
                    "Built a Python NLP candidate-matching system screening 30,000+ resumes, improving match accuracy by 40%.",
                    "Created Python webhooks syncing 1,000+ records to HubSpot CRM, saving 20+ hours weekly.",
                ],
            ),
        ],
        project_bullets=[
            "Built a full-stack web app (Next.js, React, TypeScript, Supabase) connecting travelers and students across European universities.",
            "Integrated a Telegram bot for verification, listing sync, and feedback with an admin dashboard and Vitest tests.",
        ],
        skills={
            "Languages": ["Python", "Rust_HALLUCINATED", "TypeScript", "SQL"],
            "AI & ML": ["LangChain", "RAG", "QuantumComputing_FAKE", "TensorFlow"],
            "Web & Data": ["FastAPI", "React", "Next.js", "PostgreSQL (Supabase)"],
            "Cloud & Tools": ["Microsoft Azure", "Docker", "Kubernetes", "Playwright"],
        },
        cover_note="Strong match for AI Engineer role.",
    )

    tex = render_cv_latex(cfg.profile, content, compact=False)
    assert "Rust_HALLUCINATED" not in tex
    assert "QuantumComputing_FAKE" not in tex
    assert "Python" in tex and "FastAPI" in tex

    tex_file = tmp_path / "tailored_test.tex"
    tex_file.write_text(tex, encoding="utf-8")
    pdf_path, pages = compile_latex_to_pdf(tex_file)
    assert pdf_path is not None and pdf_path.exists()
    assert pages == 1
