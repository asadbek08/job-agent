from __future__ import annotations

import random
import re
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Locator, Page, Playwright, sync_playwright

from .form_filler import FormFiller
from .models import FormField, JobPosting


class SecurityChallengeError(RuntimeError):
    """Raised when LinkedIn shows a CAPTCHA, authwall, or security checkpoint."""


@dataclass
class ApplyOutcome:
    status: str  # "applied" | "dry_run_ready" | "needs_review" | "failed"
    reason: str
    screenshot_path: str = ""
    answers: dict[str, Any] | None = None


class LinkedInBot:
    def __init__(self, user_data_dir: Path, browser_cfg: dict[str, Any], pacing_cfg: dict[str, Any]):
        self.user_data_dir = user_data_dir
        self.browser_cfg = browser_cfg
        self.pacing_cfg = pacing_cfg
        self._pw: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    def __enter__(self) -> "LinkedInBot":
        self._pw = sync_playwright().start()
        headless = bool(self.browser_cfg.get("headless", False))
        slow_mo = int(self.browser_cfg.get("slow_mo_ms", 80))
        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(self.user_data_dir),
            "headless": headless,
            "slow_mo": slow_mo,
            "viewport": {"width": 1366, "height": 900},
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        if self.browser_cfg.get("use_system_chrome", True):
            try:
                self._context = self._pw.chromium.launch_persistent_context(
                    channel="chrome", **launch_kwargs
                )
            except Exception:
                self._context = self._pw.chromium.launch_persistent_context(**launch_kwargs)
        else:
            self._context = self._pw.chromium.launch_persistent_context(**launch_kwargs)

        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        self._page.set_default_timeout(15000)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._context:
            self._context.close()
        if self._pw:
            self._pw.stop()

    @property
    def page(self) -> Page:
        assert self._page is not None
        return self._page

    def human_pause(self, step: bool = False) -> None:
        if step:
            lo = float(self.pacing_cfg.get("step_delay_min_seconds", 1.0))
            hi = float(self.pacing_cfg.get("step_delay_max_seconds", 2.5))
        else:
            lo = float(self.pacing_cfg.get("min_delay_seconds", 5.0))
            hi = float(self.pacing_cfg.get("max_delay_seconds", 12.0))
        time.sleep(random.uniform(lo, hi))

    def _check_security_block(self) -> None:
        url = self.page.url.lower()
        if any(tok in url for tok in ("/checkpoint/", "/authwall", "captcha", "/login")):
            raise SecurityChallengeError(
                f"LinkedIn requires manual login or security verification (current URL: {self.page.url}). "
                "Run `login.sh` and complete verification manually."
            )

    def ensure_logged_in(self) -> None:
        self.page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
        self.human_pause(step=True)
        self._check_security_block()

    def login_interactive(self) -> None:
        self.page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded")
        print("\nBrowser opened at LinkedIn login.")
        print("Log in manually (and finish any 2FA/checkpoint), then press ENTER here to save the session...")
        input()
        self.page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
        self.human_pause(step=True)
        self._check_security_block()
        print("Session saved cleanly in ./user_data")

    def search_job_ids(self, query_cfg: dict[str, Any]) -> list[str]:
        """Collect LinkedIn job IDs resilient to LinkedIn's obfuscated atomic CSS classes.
        Works by reading currentJobId/hrefs AND clicking left-pane role=button job cards."""
        keywords = query_cfg["keywords"]
        location = query_cfg["location"]
        geo_id = str(query_cfg.get("geo_id") or "").strip()
        if not geo_id and location.strip().lower() == "italy":
            geo_id = "103350119"
        time_posted = query_cfg.get("time_posted", "r604800")
        easy_only = bool(query_cfg.get("easy_apply_only", False))
        max_pages = int(query_cfg.get("max_pages", 1))

        found_ids: list[str] = []
        seen: set[str] = set()

        def _record_id(jid: str) -> None:
            if jid and jid not in seen:
                seen.add(jid)
                found_ids.append(jid)

        for page_idx in range(max_pages):
            params: dict[str, str] = {
                "keywords": keywords,
                "location": location,
                "f_TPR": time_posted,
                "start": str(page_idx * 25),
            }
            if geo_id:
                params["geoId"] = geo_id
            if easy_only:
                params["f_AL"] = "true"
            url = "https://www.linkedin.com/jobs/search/?" + urllib.parse.urlencode(params)
            self.page.goto(url, wait_until="domcontentloaded")
            time.sleep(3.5)
            self._check_security_block()

            # 1) Grab any IDs already present in URL or anchors
            for m in re.finditer(r"(?:currentJobId=|/jobs/view/)(\d{8,12})", self.page.url):
                _record_id(m.group(1))

            # 2) Scroll left results pane to materialize lazy job cards
            self.page.evaluate("""() => {
                const panes = Array.from(document.querySelectorAll('div, ul')).filter(el => {
                    const r = el.getBoundingClientRect();
                    return r.x < 500 && r.height > 300 && el.scrollHeight > el.clientHeight + 150;
                });
                for (const p of panes) {
                    p.scrollTop = p.scrollHeight * 0.5;
                }
            }""")
            time.sleep(1.0)
            self.page.evaluate("""() => {
                const panes = Array.from(document.querySelectorAll('div, ul')).filter(el => {
                    const r = el.getBoundingClientRect();
                    return r.x < 500 && r.height > 300 && el.scrollHeight > el.clientHeight + 150;
                });
                for (const p of panes) {
                    p.scrollTop = p.scrollHeight;
                }
            }""")
            time.sleep(1.0)
            self.page.evaluate("""() => {
                const panes = Array.from(document.querySelectorAll('div, ul')).filter(el => {
                    const r = el.getBoundingClientRect();
                    return r.x < 500 && r.height > 300 && el.scrollHeight > el.clientHeight + 150;
                });
                for (const p of panes) {
                    p.scrollTop = 0;
                }
            }""")
            time.sleep(0.5)

            # 3) Check any anchor hrefs or data-job-id attributes
            raw_ids = self.page.evaluate(r"""() => {
                const ids = [];
                document.querySelectorAll('[data-occludable-job-id], [data-job-id]').forEach(el => {
                    const v = el.getAttribute('data-occludable-job-id') || el.getAttribute('data-job-id');
                    if (v) ids.push(v);
                });
                document.querySelectorAll('a[href*="/jobs/view/"], a[href*="currentJobId="]').forEach(a => {
                    const h = a.getAttribute('href') || '';
                    const m = h.match(/(?:currentJobId=|\/jobs\/view\/)(\d{8,12})/);
                    if (m) ids.push(m[1]);
                });
                return ids;
            }""")
            for jid in raw_ids:
                _record_id(str(jid))

            # 4) Click through left-pane div[role="button"] job cards only if anchor extraction yielded < 15 IDs
            card_count = 0
            if len(raw_ids) < 15:
                card_count = self.page.evaluate("""() => {
                    const cards = Array.from(document.querySelectorAll('div[role="button"]')).filter(el => {
                        const r = el.getBoundingClientRect();
                        const txt = (el.innerText || '').trim();
                        return r.x < 560 && r.width > 200 && r.height >= 65 && r.height <= 280 && txt.length > 20;
                    });
                    cards.forEach((el, idx) => el.setAttribute('data-agent-card-idx', String(idx)));
                    return cards.length;
                }""")

                for idx in range(min(int(card_count), 20)):
                    try:
                        card = self.page.locator(f'div[data-agent-card-idx="{idx}"]').first
                        if card.count() == 0:
                            continue
                        card.scroll_into_view_if_needed(timeout=2000)
                        card.click(timeout=2500)
                        time.sleep(0.7)
                        m = re.search(r"currentJobId=(\d{8,12})", self.page.url)
                        if m:
                            _record_id(m.group(1))
                    except Exception:
                        continue

            if int(card_count) == 0 and len(raw_ids) == 0:
                break
            self.human_pause(step=True)

        return found_ids

    def inspect_job(self, job_id: str, source_query: str = "") -> JobPosting | None:
        url = f"https://www.linkedin.com/jobs/view/{job_id}/"
        self.page.goto(url, wait_until="domcontentloaded")
        time.sleep(3.5)
        self._check_security_block()

        # Wait briefly for main content to hydrate
        try:
            self.page.wait_for_function(
                "() => (document.querySelector('main') || document.body).innerText.length > 300",
                timeout=8000,
            )
        except Exception:
            pass

        # Expand full description if collapsed
        for btn_text in ("See more", "Show more", "Mostra altro", "… more", "... more"):
            btn = self.page.locator(f"button:has-text('{btn_text}')").first
            if btn.count() > 0:
                try:
                    if btn.is_visible():
                        btn.click(timeout=1500)
                        time.sleep(0.4)
                except Exception:
                    pass

        page_data = self.page.evaluate("""() => {
            const main = document.querySelector('main') || document.body;
            const mainText = (main.innerText || '').trim();
            const docTitle = document.title || '';
            return { mainText, docTitle };
        }""")
        main_text: str = page_data.get("mainText", "")
        doc_title: str = page_data.get("docTitle", "")

        # Skip already-applied jobs
        if re.search(r"(?:^|\n)\s*(?:Applied\s+(?:on|\d+|today|yesterday)|Candidatura inviata)", main_text, re.IGNORECASE):
            return None

        # Parse title & company reliably from document.title ("Role | Company | LinkedIn")
        title = "Unknown Role"
        company = "Unknown Company"
        parts = [p.strip() for p in doc_title.split("|")]
        if len(parts) >= 3 and "linkedin" in parts[-1].lower():
            title = parts[0] or title
            company = parts[1] or company
        elif len(parts) == 2 and "linkedin" in parts[-1].lower():
            title = parts[0] or title

        # Fallback parse from top lines of main_text
        top_lines = [ln.strip() for ln in main_text.splitlines() if ln.strip()][:8]
        location = "Italy"
        for ln in top_lines:
            if "·" in ln and any(k in ln.lower() for k in ("ago", "fa", "applicant", "clicked", "candidat", "italy", "italia", "turin", "milan", "rome", "bologna", "torino", "milano", "roma")):
                location = ln.split("·")[0].strip()
                break

        # Extract "About the job" / "Informazioni sull'offerta di lavoro" section cleanly
        description = self._extract_description_from_text(main_text)

        easy_btn = self._find_easy_apply_button()
        is_easy_apply = easy_btn is not None

        external_url: str | None = None
        if not is_easy_apply:
            external_url = self._find_external_apply_url()

        return JobPosting(
            job_id=job_id,
            title=title,
            company=company,
            location=location,
            url=url,
            description=description,
            is_easy_apply=is_easy_apply,
            external_apply_url=external_url,
            source_query=source_query,
        )

    def _extract_description_from_text(self, main_text: str) -> str:
        start_markers = [
            "About the job",
            "Informazioni sull'offerta di lavoro",
            "Informazioni sul lavoro",
        ]
        end_markers = [
            "This job alert is on",
            "Set alert for similar jobs",
            "Unlock hiring insights",
            "About the company",
            "Informazioni sull'azienda",
            "More jobs",
            "Altre offerte di lavoro",
        ]
        text = main_text
        for sm in start_markers:
            idx = text.find(sm)
            if idx != -1:
                text = text[idx + len(sm):]
                break
        for em in end_markers:
            idx = text.find(em)
            if idx != -1 and idx > 120:
                text = text[:idx]
                break
        return text.strip()

    def _find_easy_apply_button(self) -> Locator | None:
        candidates = [
            "button[aria-label*='Easy Apply' i]",
            "button[aria-label*='Candidatura semplice' i]",
            "button:has-text('Easy Apply')",
            "button:has-text('Candidatura semplice')",
        ]
        for sel in candidates:
            loc = self.page.locator(sel).first
            if loc.count() > 0:
                try:
                    if loc.is_visible() and loc.is_enabled():
                        return loc
                except Exception:
                    continue
        return None

    def _find_external_apply_url(self) -> str | None:
        selectors = [
            "a[aria-label*='Apply on company website' i]",
            "a[aria-label*='Candidati sul sito' i]",
            "a[data-tracking-control-name*='apply' i]",
            "a[href*='linkedin.com/safety/go/']:has-text('Apply')",
            "a[href*='linkedin.com/safety/go/']:has-text('Candidati')",
            "a:has-text('Apply')",
            "a:has-text('Candidati')",
        ]
        for sel in selectors:
            loc = self.page.locator(sel).first
            if loc.count() > 0:
                try:
                    href = loc.get_attribute("href") or ""
                    if not href:
                        continue
                    if "linkedin.com/safety/go/" in href:
                        parsed = urllib.parse.urlparse(href)
                        qs = urllib.parse.parse_qs(parsed.query)
                        if "url" in qs and qs["url"]:
                            return qs["url"][0]
                    if href.startswith("http") and "linkedin.com/jobs/search" not in href and "linkedin.com/in/" not in href:
                        return href
                except Exception:
                    continue
        return None

    def apply_easy_apply(
        self,
        job: JobPosting,
        pdf_path: Path,
        form_filler: FormFiller,
        *,
        auto_submit: bool,
        audit_dir: Path,
    ) -> ApplyOutcome:
        audit_dir.mkdir(parents=True, exist_ok=True)
        answers_log: dict[str, Any] = {}

        easy_btn = self._find_easy_apply_button()
        if easy_btn is None:
            return ApplyOutcome(status="failed", reason="Easy Apply button not found on page")

        easy_btn.click()
        self.human_pause(step=True)

        modal_sel = "dialog[open], dialog, div[role='dialog'], .jobs-easy-apply-modal"
        try:
            self.page.wait_for_selector(modal_sel, state="visible", timeout=6000)
        except Exception:
            pass
        modal = self.page.locator(modal_sel).first
        if modal.count() == 0 or not modal.is_visible():
            return ApplyOutcome(status="failed", reason="Easy Apply modal did not open")
        try:
            modal.locator(
                "button:has-text('Next'), button:has-text('Review'), button:has-text('Submit'), "
                "button:has-text('Avanti'), button:has-text('Rivedi'), button:has-text('Invia'), input"
            ).first.wait_for(state="visible", timeout=7000)
        except Exception:
            pass

        prev_modal_sig = ""
        stagnant_steps = 0
        for step_num in range(1, 13):
            self._check_security_block()
            try:
                cur_sig = re.sub(r"\s+", " ", modal.inner_text(timeout=2000) or "")[:400]
            except Exception:
                cur_sig = ""
            if cur_sig and cur_sig == prev_modal_sig:
                stagnant_steps += 1
            else:
                stagnant_steps = 0
                prev_modal_sig = cur_sig
            if stagnant_steps >= 2:
                shot = audit_dir / f"stalled_{job.job_id}_step{step_num}.png"
                try:
                    self.page.screenshot(path=str(shot))
                except Exception:
                    shot = Path("")
                # Extract any visible error/required hint in the modal
                hint_lines = [
                    ln.strip()
                    for ln in (modal.inner_text() or "").splitlines()
                    if re.search(r"please enter|make a selection|enter a valid|required|must be|inserisci|seleziona|obbligatori|valido", ln, re.IGNORECASE)
                ]
                detail = "; ".join(dict.fromkeys(hint_lines))[:220] if hint_lines else "Step did not advance after clicking Next"
                self._dismiss_modal()
                return ApplyOutcome(
                    status="needs_review",
                    reason=f"Stalled at Easy Apply step {step_num}: {detail}",
                    screenshot_path=str(shot),
                    answers=answers_log,
                )

            # 1) Upload & select tailored resume if this is the Resume step (once per application)
            if "resume_uploaded" not in answers_log:
                upload_err = self._try_upload_tailored_resume(modal, pdf_path, answers_log)
                if upload_err:
                    self._dismiss_modal()
                    return ApplyOutcome(status="needs_review", reason=upload_err)

            # 2) Extract & fill visible form fields
            skip_reason = self._fill_modal_step(modal, job, form_filler, answers_log)
            if skip_reason:
                shot = audit_dir / f"needs_review_{job.job_id}_step{step_num}.png"
                try:
                    self.page.screenshot(path=str(shot))
                except Exception:
                    shot = Path("")
                self._dismiss_modal()
                return ApplyOutcome(
                    status="needs_review",
                    reason=skip_reason,
                    screenshot_path=str(shot),
                    answers=answers_log,
                )

            # 3) Check for Submit button first
            submit_btn = self._first_visible(modal, [
                "button[aria-label='Submit application']",
                "button[aria-label*='Submit application' i]",
                "button:has-text('Submit application')",
                "button:has-text('Invia candidatura')",
            ])
            if submit_btn is not None:
                shot = audit_dir / f"pre_submit_{job.job_id}.png"
                try:
                    self.page.screenshot(path=str(shot))
                except Exception:
                    shot = Path("")

                if not auto_submit:
                    self._dismiss_modal()
                    return ApplyOutcome(
                        status="dry_run_ready",
                        reason="All Easy Apply steps filled cleanly (stopped before Submit in dry-run mode)",
                        screenshot_path=str(shot),
                        answers=answers_log,
                    )

                submit_btn.click()
                self.human_pause(step=True)
                self._close_post_submit_dialog()
                return ApplyOutcome(
                    status="applied",
                    reason="Easy Apply submitted successfully",
                    screenshot_path=str(shot),
                    answers=answers_log,
                )

            # 4) Otherwise advance via Next / Continue / Review
            next_btn = self._first_visible(modal, [
                "button[aria-label='Review your application']",
                "button:has-text('Review')",
                "button:has-text('Rivedi')",
                "button[aria-label='Continue to next step']",
                "button:has-text('Next')",
                "button:has-text('Avanti')",
            ])
            if next_btn is None:
                shot = audit_dir / f"stuck_{job.job_id}_step{step_num}.png"
                try:
                    self.page.screenshot(path=str(shot))
                except Exception:
                    shot = Path("")
                self._dismiss_modal()
                return ApplyOutcome(
                    status="needs_review",
                    reason=f"Could not find Next/Review/Submit button at step {step_num}",
                    screenshot_path=str(shot),
                    answers=answers_log,
                )

            next_btn.click()
            self.human_pause(step=True)

            # Check for inline validation errors after clicking Next (ignore success toasts like "Resume uploaded successfully")
            err_loc = modal.locator(".artdeco-inline-feedback--error, [role='alert']")
            if err_loc.count() > 0:
                raw_alerts = [t.strip() for t in err_loc.all_inner_texts() if t.strip()]
                benign_phrases = (
                    "uploaded successfully",
                    "resume uploaded",
                    "caricato con successo",
                    "saved",
                    "salvato",
                )
                err_texts = [
                    t for t in raw_alerts
                    if not any(bp in t.lower() for bp in benign_phrases)
                ]
                if err_texts:
                    shot = audit_dir / f"validation_err_{job.job_id}_step{step_num}.png"
                    try:
                        self.page.screenshot(path=str(shot))
                    except Exception:
                        shot = Path("")
                    self._dismiss_modal()
                    return ApplyOutcome(
                        status="needs_review",
                        reason=f"Validation error at step {step_num}: {'; '.join(err_texts[:3])}",
                        screenshot_path=str(shot),
                        answers=answers_log,
                    )

        self._dismiss_modal()
        return ApplyOutcome(status="needs_review", reason="Exceeded max Easy Apply steps (12)")

    def _try_upload_tailored_resume(
        self,
        modal: Locator,
        pdf_path: Path,
        answers_log: dict[str, Any],
    ) -> str | None:
        """Select or upload the requested CV on LinkedIn's Resume step.
        Fast path: if a saved resume with the exact same filename (e.g., default CV) is already
        present in LinkedIn's list, simply select its radio button without re-uploading."""
        file_inputs = modal.locator("input[type='file']")
        up_btn = self._first_visible(modal, [
            "button:has-text('Upload resume')",
            "button:has-text('Carica curriculum')",
            "button:has-text('Carica CV')",
            "label:has-text('Upload resume')",
            "label:has-text('Carica curriculum')",
        ])

        is_resume_step = file_inputs.count() > 0 or up_btn is not None
        if not is_resume_step:
            return None

        # Fast path: check if pdf_path.name is already in the saved resume list
        try:
            selected_existing = modal.evaluate(
                """(el, targetName) => {
                    const radios = Array.from(el.querySelectorAll('input[type="radio"]'));
                    for (const r of radios) {
                        // Walk up a couple containers to inspect the resume card text
                        let card = r.closest('label') || r.parentElement;
                        for (let d = 0; d < 4 && card && !card.innerText.includes('.pdf'); d++) {
                            card = card.parentElement;
                        }
                        if (card && card.innerText && card.innerText.includes(targetName)) {
                            if (!r.checked) r.click();
                            return true;
                        }
                    }
                    return false;
                }""",
                pdf_path.name,
            )
            if selected_existing:
                answers_log["resume_uploaded"] = f"{pdf_path.name} (existing)"
                time.sleep(0.5)
                return None
        except Exception:
            pass

        uploaded = False
        if file_inputs.count() > 0:
            try:
                file_inputs.first.set_input_files(str(pdf_path))
                uploaded = True
            except Exception as exc:
                return f"Failed uploading CV via file input: {exc}"
        elif up_btn is not None:
            try:
                with self.page.expect_file_chooser(timeout=8000) as fc_info:
                    up_btn.click()
                fc_info.value.set_files(str(pdf_path))
                uploaded = True
            except Exception as exc:
                return f"Failed uploading CV via file chooser: {exc}"

        if not uploaded:
            return None

        # Wait for LinkedIn to process the uploaded PDF and insert it at the top of the list
        time.sleep(3.5)
        try:
            radios = modal.locator("input[type='radio']")
            if radios.count() > 0 and not radios.first.is_checked():
                radios.first.check(force=True)
                time.sleep(0.4)
        except Exception:
            pass

        answers_log["resume_uploaded"] = pdf_path.name
        self.human_pause(step=True)
        return None

    def _first_visible(self, parent: Locator, selectors: list[str]) -> Locator | None:
        for sel in selectors:
            loc = parent.locator(sel).first
            if loc.count() > 0:
                try:
                    if loc.is_visible() and loc.is_enabled():
                        return loc
                except Exception:
                    continue
        return None

    def _fill_modal_step(
        self,
        modal: Locator,
        job: JobPosting,
        form_filler: FormFiller,
        answers_log: dict[str, Any],
    ) -> str | None:
        # A. Radio groups (group all input[type='radio'] inside modal by `name` — handles LinkedIn 2026 div-based radios)
        radio_groups = modal.evaluate(r"""root => {
            const inputs = Array.from(root.querySelectorAll('input[type="radio"]'));
            const byName = new Map();
            inputs.forEach((inp, globalIdx) => {
                const key = inp.name || ('__unnamed_' + globalIdx);
                if (!byName.has(key)) byName.set(key, []);
                byName.get(key).push({ inp, globalIdx });
            });
            const groups = [];
            for (const [name, items] of byName.entries()) {
                const alreadyChecked = items.some(({ inp }) => inp.checked);
                if (alreadyChecked) continue;
                const opts = items.map(({ inp, globalIdx }) => {
                    let txt = '';
                    if (inp.id) {
                        const l = root.querySelector(`label[for="${CSS.escape(inp.id)}"]`);
                        if (l) txt = (l.innerText || '').trim();
                    }
                    if (!txt) {
                        const wrap = inp.closest('label') || inp.parentElement;
                        if (wrap) txt = (wrap.innerText || '').trim();
                    }
                    if (!txt && inp.parentElement && inp.parentElement.parentElement) {
                        const gp = inp.parentElement.parentElement;
                        const sib = gp.querySelector('label, span, p');
                        if (sib) txt = (sib.innerText || '').trim();
                    }
                    if (!txt) {
                        const v = (inp.value || '').trim();
                        if (v && v.toLowerCase() !== 'on') txt = v;
                    }
                    return { globalIdx, id: inp.id || '', txt };
                }).filter(o => o.txt);
                if (!opts.length) continue;

                // Find the smallest common ancestor of all inputs in this group to extract the question label
                let container = items[0].inp.parentElement;
                while (container && container !== root && !items.every(({ inp }) => container.contains(inp))) {
                    container = container.parentElement;
                }
                let label = '';
                if (container) {
                    const legend = container.querySelector('legend');
                    if (legend) label = (legend.innerText || '').trim();
                    if (!label) {
                        const ariaBy = container.getAttribute('aria-labelledby');
                        if (ariaBy) {
                            label = ariaBy.split(/\s+/).map(id => document.getElementById(id)?.innerText || '').join(' ').trim();
                        }
                    }
                    if (!label) {
                        const optSet = new Set(opts.map(o => o.txt));
                        // Check container itself, and if only options are inside it, step up one parent
                        for (let hop = 0; hop < 3 && container && container !== root && !label; hop++) {
                            const lines = (container.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
                            const q = lines.find(ln => !optSet.has(ln) && !/^(this field is required|campo obbligatorio|required)$/i.test(ln));
                            if (q) { label = q; break; }
                            container = container.parentElement;
                        }
                    }
                }
                groups.push({ name, label: label || name, opts });
            }
            return groups;
        }""")

        all_radios = modal.locator("input[type='radio']")
        for gi, grp in enumerate(radio_groups or []):
            try:
                label = (grp.get("label") or "").strip() or f"Radio group {gi}"
                opts_list = grp.get("opts") or []
                options = [o["txt"] for o in opts_list]
                if not options:
                    continue
                field = FormField(
                    field_id=f"radio_{gi}",
                    label=label,
                    field_type="radio",
                    required=True,
                    options=options,
                )
                decision = form_filler.decide(field, job)
                if decision.needs_human or not isinstance(decision.value, str):
                    return f"Needs human answer for radio '{label}': {decision.reason}"
                chosen = None
                for o in opts_list:
                    if o["txt"].lower() == decision.value.lower():
                        chosen = o
                        break
                if chosen is None:
                    for o in opts_list:
                        if decision.value.lower() in o["txt"].lower():
                            chosen = o
                            break
                if chosen is not None:
                    rad_loc = all_radios.nth(chosen["globalIdx"])
                    rad_loc.scroll_into_view_if_needed(timeout=2500)
                    # Click the label first (most reliable in React/LinkedIn), fallback to force-check input
                    cid = chosen.get("id") or ""
                    clicked = False
                    if cid:
                        lbl_loc = modal.locator(f"label[for='{cid}']").first
                        if lbl_loc.count() > 0:
                            try:
                                lbl_loc.click(timeout=2500)
                                clicked = True
                            except Exception:
                                pass
                    if not clicked or not rad_loc.is_checked():
                        try:
                            rad_loc.click(force=True, timeout=2500)
                        except Exception:
                            rad_loc.check(force=True)
                    answers_log[label] = chosen["txt"]
            except Exception:
                continue

        # B. Select dropdowns
        selects = modal.locator("select")
        for i in range(selects.count()):
            sel = selects.nth(i)
            try:
                if not sel.is_visible():
                    continue
                cur = sel.input_value()
                if cur and cur.lower() not in ("select an option", "seleziona un'opzione", ""):
                    continue
                sid = sel.get_attribute("id") or ""
                label = self._label_for_control(modal, sel, sid) or f"Select {i}"
                raw_opts = sel.locator("option").all_inner_texts()
                options = [
                    o.strip()
                    for o in raw_opts
                    if o.strip() and o.strip().lower() not in ("select an option", "seleziona un'opzione")
                ]
                field = FormField(
                    field_id=sid or f"select_{i}",
                    label=label,
                    field_type="select",
                    required=True,
                    options=options,
                )
                decision = form_filler.decide(field, job)
                if decision.needs_human or not isinstance(decision.value, str):
                    return f"Needs human answer for dropdown '{label}': {decision.reason}"
                sel.select_option(label=decision.value)
                answers_log[label] = decision.value
            except Exception:
                continue

        # C. Text / number / tel / email / textarea inputs
        inputs = modal.locator("input[type='text'], input[type='number'], input[type='tel'], input[type='email'], textarea")
        for i in range(inputs.count()):
            inp = inputs.nth(i)
            try:
                if not inp.is_visible() or not inp.is_enabled():
                    continue
                iid = inp.get_attribute("id") or ""
                label = self._label_for_control(modal, inp, iid) or inp.get_attribute("placeholder") or f"Input {i}"
                tag = inp.evaluate("el => el.tagName.toLowerCase()")
                itype = (inp.get_attribute("type") or "text").lower()
                cur = (inp.input_value() or "").strip()
                is_phone = itype == "tel" or bool(re.search(r"phone|mobile|cellulare|telefono", label, re.IGNORECASE))

                if cur and not is_phone:
                    continue

                if is_phone and label.startswith("Input "):
                    label = "Mobile phone number"

                ftype = "textarea" if tag == "textarea" else ("number" if itype == "number" else "text")
                required = inp.get_attribute("required") is not None or inp.get_attribute("aria-required") == "true"
                field = FormField(
                    field_id=iid or f"input_{i}",
                    label=label,
                    field_type=ftype,
                    required=required,
                    current_value=cur,
                )
                decision = form_filler.decide(field, job)
                if decision.needs_human:
                    if cur:
                        continue
                    return f"Needs human answer for '{label}': {decision.reason}"
                if decision.value is not None and str(decision.value).strip():
                    target_val = str(decision.value).strip()
                    if is_phone:
                        # Always enforce verified profile phone number over stale LinkedIn prefill
                        if re.sub(r"\D", "", cur) != re.sub(r"\D", "", target_val):
                            inp.click()
                            inp.fill("")
                            inp.fill(target_val)
                            answers_log[label] = target_val
                    else:
                        inp.fill(target_val)
                        if (inp.get_attribute("role") or "").lower() == "combobox" or inp.get_attribute("aria-autocomplete"):
                            time.sleep(0.6)
                            sug = self.page.locator("[role='option'], .basic-typeahead__selectable").first
                            if sug.count() > 0 and sug.is_visible():
                                try:
                                    sug.click(timeout=2000)
                                except Exception:
                                    pass
                        answers_log[label] = target_val
            except Exception:
                continue

        # D. Checkboxes
        checks = modal.locator("input[type='checkbox']")
        for i in range(checks.count()):
            chk = checks.nth(i)
            try:
                if not chk.is_visible() or chk.is_checked():
                    continue
                cid = chk.get_attribute("id") or ""
                label = self._label_for_control(modal, chk, cid)
                if not label:
                    continue
                if "follow" in label.lower() or "segui" in label.lower():
                    continue
                required = chk.get_attribute("required") is not None or chk.get_attribute("aria-required") == "true"
                field = FormField(
                    field_id=cid or f"chk_{i}",
                    label=label,
                    field_type="checkbox",
                    required=required,
                )
                decision = form_filler.decide(field, job)
                if decision.needs_human and required:
                    return f"Needs human decision for checkbox '{label}': {decision.reason}"
                if decision.value is True:
                    modal.locator(f"label[for='{cid}']").first.click() if cid and modal.locator(f"label[for='{cid}']").count() > 0 else chk.check()
                    answers_log[label] = True
            except Exception:
                continue

        return None

    def _label_for_control(self, modal: Locator, ctrl: Locator, elem_id: str) -> str:
        if elem_id:
            lab = modal.locator(f"label[for='{elem_id}']").first
            if lab.count() > 0:
                try:
                    txt = lab.inner_text().strip()
                    if txt:
                        return txt
                except Exception:
                    pass
        aria = ctrl.get_attribute("aria-label")
        if aria:
            return aria.strip()
        return ""

    def _dismiss_modal(self) -> None:
        try:
            close_btn = self.page.locator("dialog button[aria-label='Dismiss'], dialog button[aria-label='Chiudi'], button[aria-label='Dismiss'], button[aria-label='Chiudi']").first
            if close_btn.count() > 0 and close_btn.is_visible():
                close_btn.click(timeout=2500)
                time.sleep(0.8)
            discard = self.page.locator("button[data-control-name='discard_application_confirm_btn'], button:has-text('Discard'), button:has-text('Elimina'), button:has-text('Scarta')").first
            if discard.count() > 0 and discard.is_visible():
                discard.click(timeout=2500)
                time.sleep(0.6)
        except Exception:
            pass

    def _close_post_submit_dialog(self) -> None:
        try:
            done_btn = self.page.locator("button:has-text('Done'), button:has-text('Fine'), button[aria-label='Dismiss']").first
            if done_btn.count() > 0 and done_btn.is_visible():
                done_btn.click(timeout=3000)
        except Exception:
            pass
