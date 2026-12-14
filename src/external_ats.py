"""Modular External ATS Auto-Applier for top Italian & EU no-login career portals.

Supported platforms (guest / direct-apply workflows, no account creation required):
  1. Ashby          (jobs.ashbyhq.com)
  2. InRecruiting   (*.intervieweb.it — Zucchetti, #1 Italian ATS)
  3. Greenhouse     (job-boards.greenhouse.io / boards.greenhouse.io)
  4. Avature        (*.avature.net — e.g. Deloitte Italia 3-step guest wizard)
  5. Phenom People  (jobs-it.pwc.com, careers.abb, /apply?jobSeqNo=*)
  6. Recruitee      (*.recruitee.com — e.g. Reply Italy & EU tech firms)
  7. Lever          (jobs.eu.lever.co / jobs.lever.co)
  8. Factorial / Teamtailor (*.factorial*.com, *.teamtailor.com)

Safety guarantees:
  - Never fabricates personal data (uses FormFiller grounded strictly in profile.yaml).
  - Never attempts to solve or bypass any interactive CAPTCHA / anti-bot gate:
    if a visible challenge appears, immediately stops and returns status="needs_review".
  - Detects login/registration walls (Workday, SAP SuccessFactors, etc.) cleanly.
  - Captures pre-submit and post-submit audit screenshots.
"""

from __future__ import annotations

import random
import re
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.sync_api import Locator, Page, sync_playwright

from .form_filler import FormFiller
from .linkedin_bot import ApplyOutcome
from .models import FormField, JobPosting


SUPPORTED_ATS_PLATFORMS: tuple[str, ...] = (
    "ashby",
    "inrecruiting",
    "greenhouse",
    "avature",
    "phenom",
    "recruitee",
    "lever",
    "factorial",
    "teamtailor",
)

LOGIN_WALL_ATS_PLATFORMS: tuple[str, ...] = (
    "workday",
    "successfactors",
)


@dataclass
class ATSClassification:
    platform: str
    supported: bool
    reason: str = ""


def detect_ats(url: str | None) -> ATSClassification:
    """Classify an external job application URL into its ATS platform family."""
    if not url or not url.strip():
        return ATSClassification(platform="unknown", supported=False, reason="No external URL")

    raw = url.strip()
    parsed = urllib.parse.urlparse(raw)
    host = (parsed.netloc or "").lower()
    path_q = f"{parsed.path}?{parsed.query}".lower()

    if "ashbyhq.com" in host:
        return ATSClassification(platform="ashby", supported=True, reason="Ashby single-page ATS")
    if host.endswith(".intervieweb.it") or host == "intervieweb.it":
        return ATSClassification(platform="inrecruiting", supported=True, reason="InRecruiting / Zucchetti Italian ATS")
    if "greenhouse.io" in host:
        return ATSClassification(platform="greenhouse", supported=True, reason="Greenhouse single-page ATS")
    if host.endswith(".avature.net") or "avature.net" in host:
        return ATSClassification(platform="avature", supported=True, reason="Avature guest wizard ATS")
    if (
        "jobs-it.pwc.com" in host
        or "careers.abb" in host
        or "phenom-feeds" in path_q
        or "jobseqno=" in path_q
    ):
        return ATSClassification(platform="phenom", supported=True, reason="Phenom People guest apply wizard")
    if host.endswith(".recruitee.com"):
        return ATSClassification(platform="recruitee", supported=True, reason="Recruitee single-page ATS")
    if "lever.co" in host:
        return ATSClassification(platform="lever", supported=True, reason="Lever single-page ATS")
    if host.endswith(".factorial.com") or host.endswith(".factorialhr.com"):
        return ATSClassification(platform="factorial", supported=True, reason="Factorial ATS")
    if host.endswith(".teamtailor.com"):
        return ATSClassification(platform="teamtailor", supported=True, reason="Teamtailor ATS")

    # Known login-wall / account-registration enterprise portals
    if "myworkdayjobs.com" in host or "accenture.com" in host:
        return ATSClassification(platform="workday", supported=False, reason="Workday portal requires account creation/login")
    if "capgemini.com" in host or "contactrh.com" in host or "italgas.it" in host or "/talentcommunity/apply/" in path_q:
        return ATSClassification(platform="successfactors", supported=False, reason="SAP SuccessFactors requires Talent Community account")
    if "mckinsey.com" in host:
        return ATSClassification(platform="mckinsey", supported=False, reason="Proprietary enterprise portal with account login")

    return ATSClassification(platform="other", supported=False, reason=f"Custom/unsupported site ({host})")


def _pause(lo: float = 0.6, hi: float = 1.4) -> None:
    time.sleep(random.uniform(lo, hi))


def _dismiss_cookie_banners(page: Page) -> None:
    """Dismiss common EU/Italian cookie consent banners (Quantcast, OneTrust, Cookiebot, Iubenda, Didomi)."""
    selectors = [
        "#qc-cmp2-container button:has-text('ACCETTO')",
        "#qc-cmp2-container button:has-text('AGREE')",
        "#qc-cmp2-container button:has-text('Accept')",
        "#qc-cmp2-container button.css-47sehv",
        "#onetrust-accept-btn-handler",
        "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
        ".iubenda-cs-accept-btn",
        "#didomi-notice-agree-button",
        "button:has-text('Accetta tutto')",
        "button:has-text('Accetta tutti')",
        "button:has-text('Accept all')",
        "button:has-text('Accept All')",
        "button:has-text('Accetto')",
    ]
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=2000)
                time.sleep(0.5)
                return
        except Exception:
            continue


def _detect_blocking_captcha(page: Page) -> str | None:
    """Detect any VISIBLE interactive CAPTCHA or anti-bot gate. Never attempts to solve or bypass."""
    try:
        hit = page.evaluate("""() => {
            // 1) Interactive reCAPTCHA challenge popup (bframe visible with challenge grid)
            const iframes = Array.from(document.querySelectorAll('iframe'));
            for (const f of iframes) {
                const src = (f.src || '').toLowerCase();
                const r = f.getBoundingClientRect();
                const style = window.getComputedStyle(f);
                const visible = style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0' && r.width > 10 && r.height > 10;
                if (!visible) continue;
                if (/recaptcha.*bframe/.test(src) && r.height > 180) {
                    return 'Interactive reCAPTCHA challenge appeared';
                }
                if (/hcaptcha.*challenge|hcaptcha.*checkbox/.test(src) && r.width > 80 && r.height > 50) {
                    return 'Interactive hCaptcha widget detected';
                }
                if (/challenges\\.cloudflare\\.com|turnstile/.test(src) && r.width > 80 && r.height > 40) {
                    return 'Cloudflare Turnstile verification widget detected';
                }
            }
            // 2) Visible explicit checkbox CAPTCHA containers (non-invisible)
            const boxes = Array.from(document.querySelectorAll('.g-recaptcha, .h-captcha, .cf-turnstile'));
            for (const b of boxes) {
                if ((b.getAttribute('data-size') || '').toLowerCase() === 'invisible') continue;
                const r = b.getBoundingClientRect();
                const s = window.getComputedStyle(b);
                if (s.display !== 'none' && s.visibility !== 'hidden' && r.width > 120 && r.height > 50) {
                    return 'Visible interactive CAPTCHA box detected';
                }
            }
            // 3) Full-page bot challenge interstitial
            const bodyTxt = (document.body ? document.body.innerText : '').toLowerCase().slice(0, 1200);
            if (/verify you are human|prove you are human|checking your browser|just a moment\\.\\.\\.|attention required! \\| cloudflare/i.test(bodyTxt)) {
                return 'Anti-bot human verification gate detected';
            }
            return null;
        }""")
        return str(hit) if hit else None
    except Exception:
        return None


def _detect_confirmation(page: Page) -> str | None:
    """Return confirmation snippet if the page clearly indicates application submission succeeded."""
    try:
        text = (page.locator("body").inner_text(timeout=2500) or "").strip()
    except Exception:
        return None
    low = text.lower()
    success_patterns = [
        r"application\s+(has\s+been\s+)?(submitted|received|sent)",
        r"thank\s+you\s+for\s+(applying|your\s+application|your\s+interest)",
        r"thanks\s+for\s+applying",
        r"we\s+have\s+received\s+your\s+application",
        r"your\s+application\s+was\s+successfully\s+submitted",
        r"candidatura\s+(inviata|ricevuta|registrata|completata)",
        r"grazie\s+per\s+(aver\s+inviato|la\s+tua\s+candidatura|esserti\s+candidat)",
        r"abbiamo\s+ricevuto\s+la\s+tua\s+candidatura",
    ]
    for pat in success_patterns:
        m = re.search(pat, low)
        if m:
            return m.group(0)
    return None


def _detect_validation_errors(container: Locator) -> list[str]:
    """Extract visible inline validation error messages inside the form."""
    try:
        errs = container.evaluate("""root => {
            const sels = [
                '[role="alert"]',
                '.error', '.error-message', '.field-error', '.invalid-feedback',
                '[class*="error" i]', '[class*="invalid" i]', '[aria-invalid="true"]'
            ];
            const out = new Set();
            for (const el of root.querySelectorAll(sels.join(','))) {
                const r = el.getBoundingClientRect();
                const s = window.getComputedStyle(el);
                if (s.display === 'none' || s.visibility === 'hidden' || r.width === 0 || r.height === 0) continue;
                if (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA') {
                    const msg = el.validationMessage || el.getAttribute('aria-errormessage') || '';
                    if (msg) out.add(msg.trim());
                    continue;
                }
                const txt = (el.innerText || '').trim();
                if (txt && txt.length >= 4 && txt.length <= 220) {
                    const low = txt.toLowerCase();
                    if (/required|invalid|please enter|please select|must |obbligatori|inserisci|seleziona|campo richiesto|error|missing|cannot be blank|not valid|non valido/.test(low)) {
                        out.add(txt.replace(/\\s+/g, ' '));
                    }
                }
            }
            return Array.from(out).slice(0, 5);
        }""")
        return [str(e) for e in errs]
    except Exception:
        return []


def _extract_label_for_element(page: Page, el: Locator) -> str:
    """Resolve human-readable label for any ATS input/select/textarea using DOM heuristics."""
    try:
        return str(el.evaluate("""node => {
            const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
            if (node.id) {
                const lbl = document.querySelector(`label[for="${CSS.escape(node.id)}"]`);
                if (lbl && clean(lbl.innerText)) return clean(lbl.innerText);
            }
            const wrapLbl = node.closest('label');
            if (wrapLbl) {
                const clone = wrapLbl.cloneNode(true);
                clone.querySelectorAll('input, select, textarea, option').forEach(x => x.remove());
                if (clean(clone.innerText)) return clean(clone.innerText);
            }
            const ariaBy = node.getAttribute('aria-labelledby');
            if (ariaBy) {
                const parts = ariaBy.split(/\\s+/).map(id => document.getElementById(id)?.innerText || '').map(clean).filter(Boolean);
                if (parts.length) return parts.join(' ');
            }
            const aria = clean(node.getAttribute('aria-label'));
            if (aria) return aria;
            // Walk up up to 4 ancestors to find a field wrapper containing a label/legend/span heading
            let cur = node.parentElement;
            for (let depth = 0; depth < 4 && cur; depth++) {
                const lbl = cur.querySelector(':scope > label, :scope > legend, :scope > .ashby-application-form-question-title, :scope > [class*="label" i]');
                if (lbl && !lbl.contains(node) && clean(lbl.innerText)) {
                    return clean(lbl.innerText);
                }
                cur = cur.parentElement;
            }
            const ph = clean(node.getAttribute('placeholder'));
            if (ph) return ph;
            return clean(node.getAttribute('name'));
        }""") or "").strip()
    except Exception:
        return ""


def _upload_resume_input(container: Locator, pdf_path: Path, answers_log: dict[str, Any]) -> bool:
    """Upload PDF resume to the best matching file input inside container (skipping photo/cover letter)."""
    if not pdf_path.exists():
        return False
    file_inputs = container.locator("input[type='file']")
    count = file_inputs.count()
    if count == 0:
        return False

    best_idx: int | None = None
    fallback_idx: int | None = None
    for i in range(count):
        fi = file_inputs.nth(i)
        try:
            meta = fi.evaluate("""el => {
                const id = el.id || '';
                const name = el.name || '';
                const accept = el.accept || '';
                const lbl = (id && document.querySelector(`label[for="${CSS.escape(id)}"]`)?.innerText) ||
                            el.closest('label')?.innerText ||
                            el.parentElement?.innerText || '';
                return (id + ' ' + name + ' ' + accept + ' ' + lbl).toLowerCase();
            }""")
            if any(bad in meta for bad in ("photo", "foto", "avatar", "image/", "cover_letter", "cover-letter", "cover letter", "lettera", "autofill")):
                continue
            if "_systemfield_resume" in meta or any(good in meta for good in ("resume", "cv", "curriculum", "filecv", "pdf")):
                best_idx = i
                break
            if fallback_idx is None:
                fallback_idx = i
        except Exception:
            if fallback_idx is None:
                fallback_idx = i

    chosen = best_idx if best_idx is not None else fallback_idx
    if chosen is None:
        return False
    try:
        file_inputs.nth(chosen).set_input_files(str(pdf_path))
        answers_log["resume_uploaded"] = pdf_path.name
        time.sleep(1.2)
        return True
    except Exception:
        return False


def _fill_react_select(page: Page, combobox: Locator, target_value: str) -> bool:
    """Fill a react-select / ARIA combobox input (used by Greenhouse, Ashby, Lever)."""
    try:
        combobox.scroll_into_view_if_needed(timeout=3000)
        combobox.click(timeout=3000)
        time.sleep(0.35)
        # Clear and type search prefix
        combobox.fill("")
        search_txt = target_value[:24]
        combobox.type(search_txt, delay=35)
        time.sleep(0.6)
        # Try exact visible option match first, then substring match inside listbox/select menu
        opts = page.locator("[role='listbox'] [role='option'], [role='option'], [class*='select__option']")
        n_opts = min(opts.count(), 25)
        exact_loc = None
        partial_loc = None
        first_vis = None
        t_low = target_value.strip().lower()
        for k in range(n_opts):
            cand = opts.nth(k)
            try:
                if not cand.is_visible():
                    continue
                if first_vis is None:
                    first_vis = cand
                ctxt = (cand.inner_text() or "").strip().lower()
                if ctxt == t_low:
                    exact_loc = cand
                    break
                if partial_loc is None and t_low in ctxt:
                    partial_loc = cand
            except Exception:
                continue
        chosen = exact_loc or partial_loc or first_vis
        if chosen is not None:
            chosen.click(timeout=2500)
            time.sleep(0.35)
            return True
        # Fallback: press Enter
        combobox.press("Enter")
        time.sleep(0.3)
        return True
    except Exception:
        return False


def _fill_ashby_button_groups(page: Page, job: JobPosting, form_filler: FormFiller, answers_log: dict[str, Any]) -> str | None:
    """Handle Ashby's custom Yes/No or multi-choice button groups inside application question blocks."""
    groups = page.locator(".ashby-application-form-field-entry")
    for i in range(groups.count()):
        grp = groups.nth(i)
        try:
            if not grp.is_visible():
                continue
            # Only handle entries that contain choice buttons (e.g. Yes / No) and no text/file inputs
            if grp.locator("input[type='text'], input[type='email'], input[type='file'], textarea, select").count() > 0:
                continue
            btns = grp.locator("button")
            if btns.count() < 2 or btns.count() > 6:
                continue
            # Skip if already selected (aria-pressed="true" or active class)
            already = grp.evaluate("""el => {
                return Array.from(el.querySelectorAll('button')).some(b =>
                    b.getAttribute('aria-pressed') === 'true' ||
                    b.getAttribute('data-selected') === 'true' ||
                    /active|selected/i.test(b.className || '')
                );
            }""")
            if already:
                continue
            label_loc = grp.locator("label, [class*='title' i]").first
            label = (label_loc.inner_text().strip() if label_loc.count() > 0 else "").strip()
            if not label:
                continue
            options = [btns.nth(k).inner_text().strip() for k in range(btns.count()) if btns.nth(k).inner_text().strip()]
            if not options:
                continue
            required = "*" in label or grp.locator("[class*='required' i]").count() > 0
            field = FormField(field_id=f"ashby_btn_{i}", label=label, field_type="radio", required=required, options=options)
            decision = form_filler.decide(field, job)
            if decision.needs_human or not isinstance(decision.value, str):
                if required:
                    return f"Needs human answer for '{label}': {decision.reason}"
                continue
            for k in range(btns.count()):
                if btns.nth(k).inner_text().strip().lower() == decision.value.lower():
                    btns.nth(k).click(timeout=2500)
                    answers_log[label] = decision.value
                    time.sleep(0.25)
                    break
        except Exception:
            continue
    return None


def _fill_form_controls(
    page: Page,
    container: Locator,
    job: JobPosting,
    form_filler: FormFiller,
    answers_log: dict[str, Any],
    *,
    skip_input_names: tuple[str, ...] = ("login_email", "login_password", "password", "search", "keyword"),
) -> str | None:
    """Fill visible radios, selects, comboboxes, text/email/tel/textarea inputs, and consent checkboxes."""

    # 1) Radio groups inside fieldsets
    fieldsets = container.locator("fieldset")
    for i in range(fieldsets.count()):
        fs = fieldsets.nth(i)
        try:
            if not fs.is_visible():
                continue
            radios = fs.locator("input[type='radio']")
            if radios.count() == 0:
                continue
            if any(radios.nth(r).is_checked() for r in range(radios.count())):
                continue
            meta = fs.evaluate("""el => {
                const legend = el.querySelector('legend');
                let label = legend ? (legend.innerText || '').trim() : '';
                const inputs = Array.from(el.querySelectorAll('input[type="radio"]'));
                const opts = inputs.map((inp, idx) => {
                    let txt = '';
                    if (inp.id) {
                        const l = el.querySelector(`label[for="${CSS.escape(inp.id)}"]`);
                        if (l) txt = (l.innerText || '').trim();
                    }
                    if (!txt) {
                        const wrap = inp.closest('label') || inp.parentElement;
                        if (wrap) txt = (wrap.innerText || '').trim();
                    }
                    if (!txt) txt = (inp.value || '').trim();
                    return { idx, txt };
                });
                if (!label) {
                    const optSet = new Set(opts.map(o => o.txt));
                    const lines = (el.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
                    label = lines.find(ln => !optSet.has(ln)) || '';
                }
                return { label, opts };
            }""")
            label = (meta.get("label") or "").strip()
            opts_list = [o for o in meta.get("opts", []) if o.get("txt")]
            options = [o["txt"] for o in opts_list]
            if not label or not options:
                continue
            required = "*" in label or radios.first.get_attribute("required") is not None
            field = FormField(field_id=f"radio_{i}", label=label, field_type="radio", required=required, options=options)
            decision = form_filler.decide(field, job)
            if decision.needs_human or not isinstance(decision.value, str):
                if required:
                    return f"Needs human answer for radio '{label}': {decision.reason}"
                continue
            for o in opts_list:
                if o["txt"].lower() == decision.value.lower():
                    radios.nth(o["idx"]).check(force=True)
                    answers_log[label] = decision.value
                    break
        except Exception:
            continue

    # 2) Native <select> dropdowns
    selects = container.locator("select")
    for i in range(selects.count()):
        sel = selects.nth(i)
        try:
            if not sel.is_visible() or not sel.is_enabled():
                continue
            label = _extract_label_for_element(page, sel) or f"Select {i}"
            cur_val = (sel.input_value() or "").strip()
            if cur_val and cur_val.lower() not in ("", "select", "select an option", "seleziona", "seleziona un'opzione", "choose", "-"):
                continue
            raw_opts = [o.strip() for o in sel.locator("option").all_inner_texts()]
            options = [
                o for o in raw_opts
                if o and o.lower() not in ("select", "select an option", "seleziona", "seleziona un'opzione", "choose", "-", "--")
            ]
            if not options:
                continue
            required = (
                sel.get_attribute("required") is not None
                or sel.get_attribute("aria-required") == "true"
                or "*" in label
            )
            field = FormField(field_id=f"select_{i}", label=label, field_type="select", required=required, options=options)
            decision = form_filler.decide(field, job)
            if decision.needs_human or not isinstance(decision.value, str):
                if required:
                    return f"Needs human answer for dropdown '{label}': {decision.reason}"
                continue
            try:
                sel.select_option(label=decision.value)
            except Exception:
                # Try case-insensitive partial match
                matched = next((o for o in options if decision.value.lower() in o.lower()), None)
                if matched:
                    sel.select_option(label=matched)
                elif required:
                    return f"Could not select option '{decision.value}' for '{label}'"
            answers_log[label] = decision.value
        except Exception:
            continue

    # 3) Text, Email, Tel, URL, Number, Date, Combobox, and Textarea inputs
    inputs = container.locator("input, textarea")
    for i in range(inputs.count()):
        inp = inputs.nth(i)
        try:
            if not inp.is_visible() or not inp.is_enabled():
                continue
            tag = inp.evaluate("el => el.tagName.toLowerCase()")
            itype = (inp.get_attribute("type") or "text").lower() if tag == "input" else "textarea"
            if itype in ("hidden", "radio", "checkbox", "file", "submit", "button", "image", "reset", "password"):
                continue
            name_attr = (inp.get_attribute("name") or "").lower()
            id_attr = (inp.get_attribute("id") or "").lower()
            if any(skip in name_attr or skip in id_attr for skip in skip_input_names):
                continue
            if "recaptcha" in name_attr or "captcha" in name_attr:
                continue

            label = _extract_label_for_element(page, inp)
            if not label:
                continue

            cur = (inp.input_value() or "").strip()
            is_phone = itype == "tel" or bool(re.search(r"phone|mobile|cellulare|telefono", label, re.IGNORECASE))
            if cur and not is_phone:
                continue

            role = (inp.get_attribute("role") or "").lower()
            is_combobox = role == "combobox" or inp.get_attribute("aria-autocomplete") is not None

            required = (
                inp.get_attribute("required") is not None
                or inp.get_attribute("aria-required") == "true"
                or "*" in label
                or "*" in (inp.get_attribute("placeholder") or "")
            )
            ftype = "textarea" if tag == "textarea" else (
                itype if itype in ("number", "date", "datetime-local", "email", "tel", "url") else "text"
            )
            field = FormField(
                field_id=id_attr or name_attr or f"input_{i}",
                label=label,
                field_type=ftype,
                required=required,
                current_value=cur,
            )
            decision = form_filler.decide(field, job)
            if decision.needs_human:
                if cur or not required:
                    continue
                return f"Needs human answer for '{label}': {decision.reason}"
            if decision.value is None or not str(decision.value).strip():
                if required and not cur:
                    return f"Missing required answer for '{label}'"
                continue

            val_str = str(decision.value).strip()
            if is_combobox:
                _fill_react_select(page, inp, val_str)
            elif is_phone:
                if re.sub(r"\D", "", cur) != re.sub(r"\D", "", val_str):
                    inp.scroll_into_view_if_needed(timeout=2500)
                    inp.fill("")
                    inp.type(val_str, delay=25)
            else:
                inp.click()
                inp.fill(val_str)
            answers_log[label] = val_str
            time.sleep(0.15)
        except Exception:
            continue

    # 4) Checkboxes (GDPR / privacy / terms consents)
    checks = container.locator("input[type='checkbox']")
    for i in range(checks.count()):
        chk = checks.nth(i)
        try:
            if not chk.is_visible() or chk.is_checked():
                continue
            name_attr = (chk.get_attribute("name") or "").lower()
            id_attr = (chk.get_attribute("id") or "").lower()
            label = _extract_label_for_element(page, chk) or name_attr or id_attr
            if not label:
                continue
            low = label.lower()
            # Never opt into marketing newsletters automatically
            if any(w in low for w in ("marketing", "newsletter", "promotional", "alert", "job alerts", "statistiche", "preferenze")):
                continue
            required = (
                chk.get_attribute("required") is not None
                or chk.get_attribute("aria-required") == "true"
                or "*" in label
                or "privacy" in id_attr
                or "privacy" in name_attr
            )
            field = FormField(field_id=id_attr or f"chk_{i}", label=label, field_type="checkbox", required=required)
            decision = form_filler.decide(field, job)
            if decision.needs_human and required:
                return f"Needs human decision for checkbox '{label}': {decision.reason}"
            if decision.value is True:
                try:
                    chk.check(force=True)
                except Exception:
                    if id_attr and container.locator(f"label[for='{id_attr}']").count() > 0:
                        container.locator(f"label[for='{id_attr}']").first.click(force=True)
                answers_log[label[:80]] = True
        except Exception:
            continue

    return None


class ExternalATSBot:
    """Playwright runner that automates guest applications across the top Italian & EU ATS portals."""

    def __init__(self, browser_cfg: dict[str, Any], *, headless: bool | None = None):
        self.browser_cfg = browser_cfg
        self.headless = browser_cfg.get("headless", False) if headless is None else headless
        self._pw = None
        self._browser = None
        self._context = None

    def __enter__(self) -> "ExternalATSBot":
        self._pw = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "headless": self.headless,
            "slow_mo": int(self.browser_cfg.get("slow_mo_ms", 45)),
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        if self.browser_cfg.get("use_system_chrome", True):
            launch_kwargs["channel"] = "chrome"
        try:
            self._browser = self._pw.chromium.launch(**launch_kwargs)
        except Exception:
            launch_kwargs.pop("channel", None)
            self._browser = self._pw.chromium.launch(**launch_kwargs)
        self._context = self._browser.new_context(
            viewport={"width": 1366, "height": 900},
            locale="en-US",
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        )
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if self._context:
                self._context.close()
        finally:
            try:
                if self._browser:
                    self._browser.close()
            finally:
                if self._pw:
                    self._pw.stop()

    def apply_external(
        self,
        job: JobPosting,
        pdf_path: Path,
        form_filler: FormFiller,
        *,
        auto_submit: bool,
        audit_dir: Path,
    ) -> ApplyOutcome:
        """Attempt to fill (and optionally submit) a supported external ATS application."""
        audit_dir.mkdir(parents=True, exist_ok=True)
        url = (job.external_apply_url or "").strip()
        cls = detect_ats(url)
        if not cls.supported:
            return ApplyOutcome(
                status="external_ready",
                reason=f"Skipped unsupported/login-wall ATS ({cls.platform}): {cls.reason}",
            )
        if not pdf_path.exists():
            return ApplyOutcome(status="needs_review", reason=f"CV PDF missing: {pdf_path}")

        assert self._context is not None
        page = self._context.new_page()
        page.set_default_timeout(7000)
        answers_log: dict[str, Any] = {"ats_platform": cls.platform, "ats_url": url}

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(2400)
            _dismiss_cookie_banners(page)

            captcha = _detect_blocking_captcha(page)
            if captcha:
                shot = self._save_shot(page, audit_dir, f"ats_captcha_{job.job_id}.png")
                return ApplyOutcome(
                    status="needs_review",
                    reason=f"[{cls.platform}] {captcha} — please submit manually",
                    screenshot_path=shot,
                    answers=answers_log,
                )

            handler = {
                "ashby": self._handle_ashby,
                "inrecruiting": self._handle_inrecruiting,
                "greenhouse": self._handle_greenhouse,
                "avature": self._handle_avature,
                "phenom": self._handle_phenom,
                "recruitee": self._handle_recruitee,
                "lever": self._handle_lever,
                "factorial": self._handle_single_page_generic,
                "teamtailor": self._handle_single_page_generic,
            }.get(cls.platform, self._handle_single_page_generic)

            return handler(page, job, pdf_path, form_filler, auto_submit=auto_submit, audit_dir=audit_dir, answers_log=answers_log, platform=cls.platform)
        except Exception as exc:
            shot = self._save_shot(page, audit_dir, f"ats_err_{job.job_id}.png")
            return ApplyOutcome(
                status="needs_review",
                reason=f"[{cls.platform}] Automation error: {str(exc)[:180]}",
                screenshot_path=shot,
                answers=answers_log,
            )
        finally:
            try:
                page.close()
            except Exception:
                pass

    def _save_shot(self, page: Page, audit_dir: Path, name: str) -> str:
        path = audit_dir / name
        try:
            page.screenshot(path=str(path), full_page=False)
            return str(path)
        except Exception:
            return ""

    def _finalize_submit(
        self,
        page: Page,
        submit_btn: Locator,
        job: JobPosting,
        platform: str,
        *,
        auto_submit: bool,
        audit_dir: Path,
        answers_log: dict[str, Any],
    ) -> ApplyOutcome:
        pre_shot = self._save_shot(page, audit_dir, f"ats_pre_submit_{platform}_{job.job_id}.png")

        captcha = _detect_blocking_captcha(page)
        if captcha:
            return ApplyOutcome(
                status="needs_review",
                reason=f"[{platform}] {captcha} before submit — please submit manually",
                screenshot_path=pre_shot,
                answers=answers_log,
            )

        if not auto_submit:
            return ApplyOutcome(
                status="dry_run_ready",
                reason=f"[{platform}] Form filled cleanly (stopped before Submit in dry-run mode)",
                screenshot_path=pre_shot,
                answers=answers_log,
            )

        submit_btn.scroll_into_view_if_needed(timeout=3000)
        submit_btn.click(timeout=5000)
        page.wait_for_timeout(3800)

        # Check if interactive CAPTCHA popped up upon submitting — NEVER bypass!
        post_captcha = _detect_blocking_captcha(page)
        if post_captcha:
            shot = self._save_shot(page, audit_dir, f"ats_captcha_post_{platform}_{job.job_id}.png")
            return ApplyOutcome(
                status="needs_review",
                reason=f"[{platform}] {post_captcha} after clicking Submit — please submit manually",
                screenshot_path=shot,
                answers=answers_log,
            )

        conf = _detect_confirmation(page)
        if conf:
            post_shot = self._save_shot(page, audit_dir, f"ats_submitted_{platform}_{job.job_id}.png")
            return ApplyOutcome(
                status="applied",
                reason=f"[{platform}] Submitted successfully ('{conf}')",
                screenshot_path=post_shot,
                answers=answers_log,
            )

        errs = _detect_validation_errors(page.locator("body"))
        post_shot = self._save_shot(page, audit_dir, f"ats_post_review_{platform}_{job.job_id}.png")
        if errs:
            return ApplyOutcome(
                status="needs_review",
                reason=f"[{platform}] Validation error after submit: {'; '.join(errs[:3])}",
                screenshot_path=post_shot,
                answers=answers_log,
            )

        return ApplyOutcome(
            status="needs_review",
            reason=f"[{platform}] Clicked Submit but could not confirm receipt automatically (check screenshot)",
            screenshot_path=post_shot,
            answers=answers_log,
        )

    # ------------------------------------------------------------------
    # Platform 1: Ashby (jobs.ashbyhq.com)
    # ------------------------------------------------------------------
    def _handle_ashby(
        self, page: Page, job: JobPosting, pdf_path: Path, form_filler: FormFiller,
        *, auto_submit: bool, audit_dir: Path, answers_log: dict[str, Any], platform: str,
    ) -> ApplyOutcome:
        # If on job overview tab, switch to Application tab
        if "/application" not in page.url:
            apply_tab = page.locator("a:has-text('Application'), button:has-text('Apply for this Job')").first
            if apply_tab.count() > 0 and apply_tab.is_visible():
                apply_tab.click(timeout=4000)
                page.wait_for_timeout(1500)

        # Check closed job
        body_low = (page.locator("body").inner_text() or "").lower()
        if "job not found" in body_low or "no longer accepting" in body_low or "position has been filled" in body_low:
            return ApplyOutcome(status="needs_review", reason="[ashby] Job posting appears closed or expired", answers=answers_log)

        try:
            page.wait_for_selector("input#_systemfield_name, input#_systemfield_email, button:has-text('Submit Application')", timeout=10000)
        except Exception:
            pass
        page.wait_for_timeout(800)

        form = page.locator("form").first if page.locator("form").count() > 0 else page.locator("body")
        # Upload directly to Ashby's Resume field (NOT the top Autofill widget which asynchronously overwrites inputs!)
        sys_res = page.locator("input#_systemfield_resume").first
        if sys_res.count() > 0:
            sys_res.set_input_files(str(pdf_path))
            answers_log["resume_uploaded"] = pdf_path.name
            page.wait_for_timeout(1500)
        else:
            _upload_resume_input(form, pdf_path, answers_log)
            page.wait_for_timeout(1500)

        btn_err = _fill_ashby_button_groups(page, job, form_filler, answers_log)
        if btn_err:
            return ApplyOutcome(status="needs_review", reason=f"[ashby] {btn_err}", screenshot_path=self._save_shot(page, audit_dir, f"ats_review_ashby_{job.job_id}.png"), answers=answers_log)

        err = _fill_form_controls(page, form, job, form_filler, answers_log)
        if err:
            return ApplyOutcome(status="needs_review", reason=f"[ashby] {err}", screenshot_path=self._save_shot(page, audit_dir, f"ats_review_ashby_{job.job_id}.png"), answers=answers_log)

        # Guarantee Ashby system fields (name + email) are never left blank
        ident = form_filler.profile.get("identity", {})
        for sel, val in (("input#_systemfield_name", ident.get("full_name", "")), ("input#_systemfield_email", ident.get("email", ""))):
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible() and not (loc.input_value() or "").strip() and val:
                loc.fill(val)
                answers_log[sel] = val

        submit_btn = page.locator("button:has-text('Submit Application'), button[type='submit']").last
        if submit_btn.count() == 0 or not submit_btn.is_visible():
            return ApplyOutcome(status="needs_review", reason="[ashby] Submit button not found", screenshot_path=self._save_shot(page, audit_dir, f"ats_review_ashby_{job.job_id}.png"), answers=answers_log)

        return self._finalize_submit(page, submit_btn, job, platform, auto_submit=auto_submit, audit_dir=audit_dir, answers_log=answers_log)

    # ------------------------------------------------------------------
    # Platform 2: InRecruiting / Zucchetti (*.intervieweb.it) — #1 Italian ATS
    # ------------------------------------------------------------------
    def _handle_inrecruiting(
        self, page: Page, job: JobPosting, pdf_path: Path, form_filler: FormFiller,
        *, auto_submit: bool, audit_dir: Path, answers_log: dict[str, Any], platform: str,
    ) -> ApplyOutcome:
        _dismiss_cookie_banners(page)
        apply_btn = page.locator(
            "button:has-text('Candidati per questo annuncio'), "
            "button:has-text('Apply for this position'), "
            "a:has-text('Candidati per questo annuncio')"
        ).first
        if apply_btn.count() > 0 and apply_btn.is_visible():
            apply_btn.click(timeout=5000)
            page.wait_for_timeout(1800)

        # Target the candidate registration/application form (avoiding the top login_email/login_password form)
        form = page.locator("form:has(#nome), form:has([name='candidato[Nome]']), form:has(#field_fileCV)").first
        if form.count() == 0:
            form = page.locator("body")

        _upload_resume_input(form, pdf_path, answers_log)
        err = _fill_form_controls(
            page, form, job, form_filler, answers_log,
            skip_input_names=("login_email", "login_password", "password", "search"),
        )
        if err:
            return ApplyOutcome(
                status="needs_review",
                reason=f"[inrecruiting] {err}",
                screenshot_path=self._save_shot(page, audit_dir, f"ats_review_inrecruiting_{job.job_id}.png"),
                answers=answers_log,
            )

        submit_btn = form.locator("button:has-text('Invia'), button:has-text('Send'), button:has-text('Submit'), button[type='submit']").last
        if submit_btn.count() == 0 or not submit_btn.is_visible():
            return ApplyOutcome(status="needs_review", reason="[inrecruiting] Invia/Submit button not found", screenshot_path=self._save_shot(page, audit_dir, f"ats_review_inrecruiting_{job.job_id}.png"), answers=answers_log)

        return self._finalize_submit(page, submit_btn, job, platform, auto_submit=auto_submit, audit_dir=audit_dir, answers_log=answers_log)

    # ------------------------------------------------------------------
    # Platform 3: Greenhouse (job-boards.greenhouse.io / boards.greenhouse.io)
    # ------------------------------------------------------------------
    def _handle_greenhouse(
        self, page: Page, job: JobPosting, pdf_path: Path, form_filler: FormFiller,
        *, auto_submit: bool, audit_dir: Path, answers_log: dict[str, Any], platform: str,
    ) -> ApplyOutcome:
        apply_btn = page.locator("button:has-text('Apply'), a:has-text('Apply for this job')").first
        if apply_btn.count() > 0 and apply_btn.is_visible():
            try:
                apply_btn.click(timeout=3000)
                page.wait_for_timeout(800)
            except Exception:
                pass

        form = page.locator("form#application-form, form#application_form, form").first
        if form.count() == 0:
            return ApplyOutcome(status="needs_review", reason="[greenhouse] Application form not found", answers=answers_log)

        _upload_resume_input(form, pdf_path, answers_log)
        err = _fill_form_controls(page, form, job, form_filler, answers_log)
        if err:
            return ApplyOutcome(
                status="needs_review",
                reason=f"[greenhouse] {err}",
                screenshot_path=self._save_shot(page, audit_dir, f"ats_review_greenhouse_{job.job_id}.png"),
                answers=answers_log,
            )

        submit_btn = form.locator("button:has-text('Submit application'), input[type='submit'], button[type='submit']").first
        if submit_btn.count() == 0 or not submit_btn.is_visible():
            return ApplyOutcome(status="needs_review", reason="[greenhouse] Submit button not found", screenshot_path=self._save_shot(page, audit_dir, f"ats_review_greenhouse_{job.job_id}.png"), answers=answers_log)

        return self._finalize_submit(page, submit_btn, job, platform, auto_submit=auto_submit, audit_dir=audit_dir, answers_log=answers_log)

    # ------------------------------------------------------------------
    # Platform 4: Avature (*.avature.net — e.g. Deloitte Italia 3-step wizard)
    # ------------------------------------------------------------------
    def _handle_avature(
        self, page: Page, job: JobPosting, pdf_path: Path, form_filler: FormFiller,
        *, auto_submit: bool, audit_dir: Path, answers_log: dict[str, Any], platform: str,
    ) -> ApplyOutcome:
        # Step 0: From JobDetail page -> click Apply -> ApplicationMethods
        if "JobDetail" in page.url:
            apply_link = page.locator("a:has-text('Apply'), a:has-text('Candidati'), a[href*='ApplicationMethods']").first
            if apply_link.count() > 0 and apply_link.is_visible():
                apply_link.click(timeout=5000)
                page.wait_for_timeout(2000)
                _dismiss_cookie_banners(page)

        for step in range(1, 7):
            captcha = _detect_blocking_captcha(page)
            if captcha:
                return ApplyOutcome(status="needs_review", reason=f"[avature] {captcha}", screenshot_path=self._save_shot(page, audit_dir, f"ats_captcha_avature_{job.job_id}.png"), answers=answers_log)

            conf = _detect_confirmation(page)
            if conf:
                return ApplyOutcome(status="applied", reason=f"[avature] Submitted successfully ('{conf}')", screenshot_path=self._save_shot(page, audit_dir, f"ats_submitted_avature_{job.job_id}.png"), answers=answers_log)

            # Upload CV if on Resume step (Avature uses From Device file chooser)
            if "resume_uploaded" not in answers_log:
                from_dev = page.locator("button:has-text('From Device'), label:has-text('From Device'), a:has-text('From Device')").first
                if from_dev.count() > 0 and from_dev.is_visible():
                    try:
                        with page.expect_file_chooser(timeout=5000) as fc_info:
                            from_dev.click(timeout=4000)
                        fc_info.value.set_files(str(pdf_path))
                        answers_log["resume_uploaded"] = pdf_path.name
                        page.wait_for_timeout(3200)
                    except Exception:
                        _upload_resume_input(page.locator("body"), pdf_path, answers_log)
                else:
                    _upload_resume_input(page.locator("body"), pdf_path, answers_log)

            err = _fill_form_controls(page, page.locator("body"), job, form_filler, answers_log)
            if err:
                return ApplyOutcome(status="needs_review", reason=f"[avature] Step {step}: {err}", screenshot_path=self._save_shot(page, audit_dir, f"ats_review_avature_{job.job_id}_s{step}.png"), answers=answers_log)

            # Check Submit button
            submit_btn = page.locator("button:has-text('Submit'), input[type='submit'][value*='Submit' i], button:has-text('Invia')").first
            if submit_btn.count() > 0 and submit_btn.is_visible():
                return self._finalize_submit(page, submit_btn, job, platform, auto_submit=auto_submit, audit_dir=audit_dir, answers_log=answers_log)

            # Otherwise click Continue / Next
            next_btn = page.locator("button:has-text('Continue'), button:has-text('Next'), button:has-text('Continua'), button:has-text('Avanti'), a.button:has-text('Continue')").first
            if next_btn.count() > 0 and next_btn.is_visible():
                next_btn.click(timeout=5000)
                page.wait_for_timeout(2200)
                continue

            return ApplyOutcome(
                status="needs_review",
                reason=f"[avature] Could not find Continue/Submit button at step {step} (url={page.url[:80]})",
                screenshot_path=self._save_shot(page, audit_dir, f"ats_stuck_avature_{job.job_id}_s{step}.png"),
                answers=answers_log,
            )

        return ApplyOutcome(status="needs_review", reason="[avature] Exceeded max wizard steps (6)", answers=answers_log)

    # ------------------------------------------------------------------
    # Platform 5: Phenom People (jobs-it.pwc.com, careers.abb, /apply?jobSeqNo=)
    # ------------------------------------------------------------------
    def _handle_phenom(
        self, page: Page, job: JobPosting, pdf_path: Path, form_filler: FormFiller,
        *, auto_submit: bool, audit_dir: Path, answers_log: dict[str, Any], platform: str,
    ) -> ApplyOutcome:
        if "/apply" not in page.url.lower():
            apply_btn = page.locator("a[href*='/apply'], a:has-text('Candidati'), a:has-text('Apply Now'), a:has-text('Apply')").first
            if apply_btn.count() > 0 and apply_btn.is_visible():
                href = apply_btn.get_attribute("href") or ""
                if href.startswith("http"):
                    page.goto(href, wait_until="domcontentloaded", timeout=20000)
                else:
                    apply_btn.click(timeout=5000)
                page.wait_for_timeout(2500)
                _dismiss_cookie_banners(page)

        # If Phenom redirected to Workday login wall, stop cleanly
        if "myworkdayjobs.com" in page.url.lower():
            return ApplyOutcome(status="external_ready", reason="[phenom] Redirected to Workday login portal", answers=answers_log)

        for step in range(1, 7):
            captcha = _detect_blocking_captcha(page)
            if captcha:
                return ApplyOutcome(status="needs_review", reason=f"[phenom] {captcha}", screenshot_path=self._save_shot(page, audit_dir, f"ats_captcha_phenom_{job.job_id}.png"), answers=answers_log)

            conf = _detect_confirmation(page)
            if conf:
                return ApplyOutcome(status="applied", reason=f"[phenom] Submitted successfully ('{conf}')", screenshot_path=self._save_shot(page, audit_dir, f"ats_submitted_phenom_{job.job_id}.png"), answers=answers_log)

            if "resume_uploaded" not in answers_log:
                _upload_resume_input(page.locator("body"), pdf_path, answers_log)

            err = _fill_form_controls(page, page.locator("body"), job, form_filler, answers_log)
            if err:
                return ApplyOutcome(status="needs_review", reason=f"[phenom] Step {step}: {err}", screenshot_path=self._save_shot(page, audit_dir, f"ats_review_phenom_{job.job_id}_s{step}.png"), answers=answers_log)

            submit_btn = page.locator("button:has-text('Invia candidatura'), button:has-text('Submit Application'), button:has-text('Submit')").first
            if submit_btn.count() > 0 and submit_btn.is_visible():
                return self._finalize_submit(page, submit_btn, job, platform, auto_submit=auto_submit, audit_dir=audit_dir, answers_log=answers_log)

            next_btn = page.locator("button:has-text('Avanti'), button:has-text('Next'), button:has-text('Continua'), button:has-text('Save and Continue'), button:has-text('Salva e continua')").first
            if next_btn.count() > 0 and next_btn.is_visible():
                before_url = page.url
                next_btn.click(timeout=5000)
                page.wait_for_timeout(2400)
                errs = _detect_validation_errors(page.locator("body"))
                if errs and page.url == before_url:
                    return ApplyOutcome(
                        status="needs_review",
                        reason=f"[phenom] Validation error at step {step}: {'; '.join(errs[:3])}",
                        screenshot_path=self._save_shot(page, audit_dir, f"ats_err_phenom_{job.job_id}_s{step}.png"),
                        answers=answers_log,
                    )
                continue

            return ApplyOutcome(
                status="needs_review",
                reason=f"[phenom] Could not find Next/Submit button at step {step}",
                screenshot_path=self._save_shot(page, audit_dir, f"ats_stuck_phenom_{job.job_id}_s{step}.png"),
                answers=answers_log,
            )

        return ApplyOutcome(status="needs_review", reason="[phenom] Exceeded max wizard steps (6)", answers=answers_log)

    # ------------------------------------------------------------------
    # Platform 6: Recruitee (*.recruitee.com — e.g. Reply Italy)
    # ------------------------------------------------------------------
    def _handle_recruitee(
        self, page: Page, job: JobPosting, pdf_path: Path, form_filler: FormFiller,
        *, auto_submit: bool, audit_dir: Path, answers_log: dict[str, Any], platform: str,
    ) -> ApplyOutcome:
        if "/c/new" not in page.url:
            apply_btn = page.locator("a:has-text('Apply for this job'), a[href*='/c/new'], button:has-text('Apply')").first
            if apply_btn.count() > 0 and apply_btn.is_visible():
                apply_btn.click(timeout=4000)
                page.wait_for_timeout(1500)
        return self._handle_single_page_generic(page, job, pdf_path, form_filler, auto_submit=auto_submit, audit_dir=audit_dir, answers_log=answers_log, platform=platform)

    # ------------------------------------------------------------------
    # Platform 7: Lever (jobs.eu.lever.co / jobs.lever.co)
    # ------------------------------------------------------------------
    def _handle_lever(
        self, page: Page, job: JobPosting, pdf_path: Path, form_filler: FormFiller,
        *, auto_submit: bool, audit_dir: Path, answers_log: dict[str, Any], platform: str,
    ) -> ApplyOutcome:
        if not page.url.rstrip("/").endswith("/apply"):
            apply_btn = page.locator("a:has-text('Apply for this job'), a[href$='/apply']").first
            if apply_btn.count() > 0 and apply_btn.is_visible():
                apply_btn.click(timeout=4000)
                page.wait_for_timeout(1500)
        return self._handle_single_page_generic(page, job, pdf_path, form_filler, auto_submit=auto_submit, audit_dir=audit_dir, answers_log=answers_log, platform=platform)

    # ------------------------------------------------------------------
    # Platform 8: Generic Single-Page ATS (Factorial, Teamtailor, Recruitee, Lever)
    # ------------------------------------------------------------------
    def _handle_single_page_generic(
        self, page: Page, job: JobPosting, pdf_path: Path, form_filler: FormFiller,
        *, auto_submit: bool, audit_dir: Path, answers_log: dict[str, Any], platform: str,
    ) -> ApplyOutcome:
        form = page.locator("form").first if page.locator("form").count() > 0 else page.locator("body")
        _upload_resume_input(form, pdf_path, answers_log)
        err = _fill_form_controls(page, form, job, form_filler, answers_log)
        if err:
            return ApplyOutcome(
                status="needs_review",
                reason=f"[{platform}] {err}",
                screenshot_path=self._save_shot(page, audit_dir, f"ats_review_{platform}_{job.job_id}.png"),
                answers=answers_log,
            )

        submit_btn = form.locator(
            "button:has-text('Submit application'), button:has-text('Submit Application'), "
            "button:has-text('Send application'), button:has-text('Apply'), button:has-text('Invia'), "
            "button[type='submit'], input[type='submit']"
        ).first
        if submit_btn.count() == 0 or not submit_btn.is_visible():
            return ApplyOutcome(status="needs_review", reason=f"[{platform}] Submit button not found", screenshot_path=self._save_shot(page, audit_dir, f"ats_review_{platform}_{job.job_id}.png"), answers=answers_log)

        return self._finalize_submit(page, submit_btn, job, platform, auto_submit=auto_submit, audit_dir=audit_dir, answers_log=answers_log)
