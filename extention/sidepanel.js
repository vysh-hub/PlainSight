// ================= PDF.js SETUP =================
pdfjsLib.GlobalWorkerOptions.workerSrc =
  chrome.runtime.getURL("lib/pdf/pdf.worker.js");

// ================= DOM ELEMENTS =================
const btn = document.getElementById("readText");
const output = document.getElementById("output");
const saveBox = document.getElementById("saveToHistory");
const saveStatus = document.getElementById("saveStatus");

// Page, LLM and error text is untrusted, so escape it before using innerHTML.
function escapeHtml(value) {
  const div = document.createElement("div");
  div.textContent = String(value ?? "");
  return div.innerHTML;
}

// ================= SAVE TO HISTORY =================
function setSaveStatus(text, state = "") {
  saveStatus.textContent = text;
  saveStatus.className = `save-status ${state}`;
}

saveBox.addEventListener("change", () => {
  setSaveStatus(saveBox.checked ? "The next analysis will be saved." : "");
});

function showSaveResult(policyOut, cookieOut) {
  const results = [["Policy", policyOut], ["Cookie", cookieOut]];
  const saved = results.filter(([, out]) => out.saved).map(([name]) => name);
  const failed = results.filter(([, out]) => !out.saved).map(([name]) => name);

  if (!failed.length) {
    setSaveStatus("Saved to history.", "saved");
  } else if (!saved.length) {
    setSaveStatus("Could not save to history.", "failed");
  } else {
    setSaveStatus(`${saved[0]} analysis saved. ${failed[0]} analysis could not be saved.`, "failed");
  }

  // One tick saves one scan: saving again takes a deliberate second tick.
  if (saved.length) saveBox.checked = false;
}

// ================= CONNECTION SETTINGS =================
const DEFAULT_SETTINGS = {
  apiUrl: "http://127.0.0.1:8000",
  dashboardUrl: "http://localhost:8501",
  apiToken: ""
};

// Only this extension's own pages may read the token, never scripts on websites.
chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });

function getSettings() {
  return chrome.storage.local.get(DEFAULT_SETTINGS);
}

function cleanServerUrl(value) {
  const url = new URL(value);
  const isLocal = ["localhost", "127.0.0.1"].includes(url.hostname);
  if (url.protocol !== "https:" && !(url.protocol === "http:" && isLocal)) {
    throw new Error("Addresses must use https, except on this computer.");
  }
  return (url.origin + url.pathname).replace(/\/+$/, "");
}

const settingsField = id => document.getElementById(id);

async function showSettings(message = "", state = "") {
  const { apiUrl, dashboardUrl, apiToken } = await getSettings();
  settingsField("apiUrl").value = apiUrl;
  settingsField("dashboardUrl").value = dashboardUrl;
  // The saved token is never put back on screen.
  settingsField("apiToken").value = "";
  settingsField("apiToken").placeholder = apiToken ? "Saved. Leave blank to keep it." : "Not set";
  settingsField("settingsStatus").textContent = message;
  settingsField("settingsStatus").className = `save-status ${state}`;
}

settingsField("settingsForm").addEventListener("submit", async event => {
  event.preventDefault();
  try {
    const changes = {
      apiUrl: cleanServerUrl(settingsField("apiUrl").value),
      dashboardUrl: cleanServerUrl(settingsField("dashboardUrl").value)
    };
    const token = settingsField("apiToken").value.trim();
    if (token) changes.apiToken = token;
    await chrome.storage.local.set(changes);
    await showSettings("Settings saved.", "saved");
  } catch (err) {
    settingsField("settingsStatus").textContent = err.message;
    settingsField("settingsStatus").className = "save-status failed";
  }
});

settingsField("forgetToken").addEventListener("click", async () => {
  await chrome.storage.local.remove("apiToken");
  await showSettings("Token removed.");
});

showSettings();

// ================= AUTO SCAN ENTRY ================= 
document.addEventListener("DOMContentLoaded", () => {
  autoScan();
});

// ================= MANUAL FALLBACK =================
btn.addEventListener("click", () => {
  autoScan(true);
});

// ================= AUTO SCAN =================
let scanning = false;

async function autoScan(isManual = false) {
  if (scanning) return; // one scan at a time, so repeated clicks cannot save twice
  scanning = true;
  btn.disabled = true;

  // Decided when the scan starts: ticking the box later applies to the next scan.
  const save = saveBox.checked;
  setSaveStatus("");

  try {
    output.innerHTML = `<li>${isManual ? "Re-scanning" : "Auto-scanning"} for policy links...</li>`;

    const links = await scanForPolicyLinks();

    if (!links) return; // restricted page, message already shown

    if (!links.length) {
      output.innerHTML = "<li>No privacy, cookie or terms link found on this page.</li>";
      return;
    }

    const priorityOrder = ["privacy", "cookie", "terms", "policy", "legal" , "conditions" , "terms and conditions" , "terms&conditions"];

    const selected =
      links.find(l =>
        priorityOrder.some(p => l.text.toLowerCase().includes(p))
      ) || links[0];

    output.innerHTML = `<li>Using policy: <b>${escapeHtml(selected.text)}</b></li>`;

    await handlePolicyLink(selected.href, save);

  } catch (err) {
    output.innerHTML = `<li>Scan failed: ${escapeHtml(err.message)}</li>`;
  } finally {
    scanning = false;
    btn.disabled = false;
    if (save && !saveStatus.textContent) {
      setSaveStatus("Nothing was saved.", "failed");
    } else if (!save && saveBox.checked) {
      setSaveStatus("The next analysis will be saved.");
    }
  }
}

async function scanForPolicyLinks() {
  const [tab] = await chrome.tabs.query({
    active: true,
    currentWindow: true
  });

  if (!tab?.url || !tab.url.startsWith("http")) {
    output.innerHTML = "<li>Cannot scan this page (restricted URL)</li>";
    return null;
  }

  const [{ result }] = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    func: () => {
      return [...document.querySelectorAll("a")]
        .map(a => ({
          text: a.innerText.trim(),
          href: a.href
        }))
        .filter(l =>
          l.text &&
          /privacy|cookie|terms|policy|legal/i.test(l.text)
        );
    }
  });

  return result || [];
}

// ================= CORE ROUTER =================
async function handlePolicyLink(url, save) {
  output.innerHTML = "<li>Collecting cookies, CMP & policy...</li>";

  const [tab] = await chrome.tabs.query({
    active: true,
    currentWindow: true
  });

  const domCookies = await getDomCookies(tab.id);
  const browserCookies = await getBrowserCookies(url);
  const cmpInfo = await getCMPInfo(tab.id);

  if (url.toLowerCase().endsWith(".pdf")) {
    await fetchPDF(url, domCookies, browserCookies, cmpInfo, save);
  } else {
    await fetchHTML(url, domCookies, browserCookies, cmpInfo, save);
  }
}

// ================= DOM COOKIES =================
async function getDomCookies(tabId) {
  const [{ result }] = await chrome.scripting.executeScript({
    target: { tabId },
    func: () => {
      return document.cookie
        .split("; ")
        .filter(Boolean)
        .map(c => {
          const [name, value] = c.split("=");
          return { name, value };
        });
    }
  });

  return result || [];
}

// ================= BROWSER COOKIES =================
function getBrowserCookies(url) {
  return new Promise(resolve => {
    chrome.runtime.sendMessage(
      { type: "GET_COOKIES", url },
      res => resolve(res?.cookies || [])
    );
  });
}

// ================= HTML POLICY =================
async function fetchHTML(url, domCookies, browserCookies, cmpInfo, save) {
  const response = await chrome.runtime.sendMessage({ type: "FETCH_POLICY", url });

  if (!response || response.error) {
    output.innerHTML = "<li>Error loading policy</li>";
    return;
  }

  const parser = new DOMParser();
  const doc = parser.parseFromString(response.html, "text/html");
  const text = doc.body.innerText;

  await buildAndRenderJSON(url, text, domCookies, browserCookies, cmpInfo, save);
}

// ================= PDF POLICY =================
async function fetchPDF(url, domCookies, browserCookies, cmpInfo, save) {
  const response = await chrome.runtime.sendMessage({ type: "FETCH_PDF", url });

  if (!response || response.error) {
    output.innerHTML = "<li>Error loading PDF</li>";
    return;
  }

  let text = "";

  try {
    const uint8Array = new Uint8Array(response.bytes);
    const pdf = await pdfjsLib.getDocument({ data: uint8Array }).promise;

    for (let i = 1; i <= pdf.numPages; i++) {
      const page = await pdf.getPage(i);
      const content = await page.getTextContent();
      text += content.items.map(item => item.str).join(" ") + "\n\n";
    }
  } catch (err) {
    output.innerHTML = `<li>PDF parse error: ${escapeHtml(err.message)}</li>`;
    return;
  }

  await buildAndRenderJSON(url, text, domCookies, browserCookies, cmpInfo, save);
}

// ================= CMP DETECTION =================
function detectCMP() {
  return {
    detected: {
      tcf: typeof window.__tcfapi === "function",
      usp: typeof window.__uspapi === "function",
      gpp: typeof window.__gpp === "function"
    },
    providers: {
      onetrust: !!window.OneTrust,
      cookiebot: !!window.Cookiebot,
      didomi: !!window.didomi,
      quantcast: !!window.__cmp
    },
    consentCookies: document.cookie
      .split("; ")
      .filter(c => /consent|optanon|euconsent/i.test(c))
      .map(c => c.split("=")[0]),
    page: location.hostname
  };
}

async function getCMPInfo(tabId) {
  const [{ result }] = await chrome.scripting.executeScript({
    target: { tabId },
    func: detectCMP
  });

  return result;
}

// Allows for a sleeping Render service, which takes about a minute to wake up.
const REQUEST_TIMEOUT_MS = 90000;

async function postToBackend(path, payload) {
  const { apiUrl, apiToken } = await getSettings();
  const headers = { "Content-Type": "application/json" };
  if (apiToken) headers.Authorization = `Bearer ${apiToken}`;

  let res;
  try {
    res = await fetch(apiUrl + path, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS)
    });
  } catch (err) {
    throw new Error(
      err.name === "TimeoutError"
        ? "The PlainSight backend took too long to respond."
        : "Cannot reach the PlainSight backend. Is it running?"
    );
  }

  if (res.status === 401) {
    throw new Error("The API token is missing or wrong. Check Connection settings.");
  }

  if (!res.ok) {
    const body = await res.json().catch(() => null);
    const reason = Array.isArray(body?.detail)
      ? body.detail.map(d => d.msg).join("; ")
      : body?.detail || "unexpected error";
    throw new Error(`Backend ${res.status}: ${reason}`);
  }

  return await res.json();
}

function runPolicySummariser(policyJSON) {
  return postToBackend("/policy/analyze", policyJSON);
}

function renderPolicyOutput(policyOut) {
  if (!policyOut) {
    return "<p>No policy analysis available.</p>";
  }

  if (policyOut.error) {
    return `<p style="color:red;">Error: ${escapeHtml(policyOut.error)}</p>`;
  }

  const {
    summary_simple,
    key_takeaways = [],
    policy_risk_score,
    risk_level
  } = policyOut;

  const riskColor =
    risk_level === "High" ? "#d32f2f" :
    risk_level === "Medium" ? "#f9a825" :
    "#2e7d32";

  return `
    <div class="policy-box">

      <h4>Summary</h4>
      <p>${escapeHtml(summary_simple || "No summary available.")}</p>

      <h4>Key Takeaways</h4>
      <ul>
        ${key_takeaways.map(k => `<li>${escapeHtml(k)}</li>`).join("")}
      </ul>

      <h4>Risk Assessment</h4>
      <p>
        <strong>Risk Level:</strong>
        <span style="color:${riskColor}; font-weight:600;">
          ${risk_level || "Unknown"}
        </span>
      </p>
      <p><strong>Risk Score:</strong> ${policy_risk_score ?? "N/A"} / 10</p>

    </div>
  `;
}

function renderCookiePolicy(cookieOut) {
  if (!cookieOut) {
    return `
      <div class="policy-box">
        <p>No cookie analysis available.</p>
      </div>
    `;
  }

  if (cookieOut.error) {
    return `
      <div class="policy-box">
        <p style="color:#dc2626;">Error: ${escapeHtml(cookieOut.error)}</p>
      </div>
    `;
  }

  return `
    <div class="policy-box">

      <h4>Summary</h4>
      <p>${escapeHtml(cookieOut.summary || "No cookie summary available.")}</p>

      <h4>Risk Assessment</h4>
      <p>
        <strong>Risk Level:</strong>
        ${cookieOut.risk_level || "Unknown"}
      </p>

      ${
        cookieOut.flags && cookieOut.flags.length
          ? `
            <h4>Flags</h4>
            <ul>
              ${cookieOut.flags.map(f => `<li>${escapeHtml(f)}</li>`).join("")}
            </ul>
          `
          : `<p style="color:#6b7280;">No major cookie flags detected.</p>`
      }

      <details>
        <summary>Technical Details</summary>
        <pre>${escapeHtml(JSON.stringify(cookieOut, null, 2).slice(0, 3000))}</pre>
      </details>

    </div>
  `;
}


function buildCookieAnalyzerPayload(url, browserCookies, cmpInfo) {
  const siteDomain = new URL(url).hostname;

const normalizedCookies = browserCookies.map(c => {
    let expiryDays = 0;

    if (c.expirationDate) {
      const now = Date.now() / 1000;
      expiryDays = Math.max(
        0,
        Math.round((c.expirationDate - now) / (60 * 60 * 24))
      );
    }

    return {
      name: c.name,
      domain: c.domain,
      expiry_days: expiryDays,
      secure: !!c.secure,
      sameSite: c.sameSite || "None"
    };
  });

  // v1 conservative consent inference (OK for now)
  const consentUI = {
    accept_clicks: 1,
    reject_clicks: 2,
    manage_preferences_visible: true,
    consent_required_to_proceed: false,
    categories: [
      {
        label: "Analytics",
        description: "Analytics cookies",
        prechecked: true
      }
    ]
  };

  return {
    site_domain: siteDomain,
    cookies: normalizedCookies,
    consent_ui: consentUI,
    cmp_detected:
      Object.keys(cmpInfo.providers)
        .filter(k => cmpInfo.providers[k])
        .join(",") || "unknown"
  };
}
function runCookieAnalyzer(cookiePayload) {
  return postToBackend("/cookies/analyze", cookiePayload);
}



// ================= BUILD JSON + RENDER =================
async function buildAndRenderJSON(url, text, domCookies, browserCookies, cmpInfo, save) {
  save = save && saveBox.checked; // unticking during the scan cancels saving

  // 🔹 Policy payload
  const policyJSON = {
    url: url,
    raw_text: text,
    captured_at: new Date().toISOString(),
    save
  };

  // 🔹 Cookie analyzer payload (MATCHES BACKEND SCHEMA)
  const cookieAnalyzerPayload = buildCookieAnalyzerPayload(
    url,
    browserCookies,
    cmpInfo
  );

  cookieAnalyzerPayload.save = save;

  output.innerHTML = `<li>Sending data to analyzers...</li>`;

  // --- POLICY ---
  let policyOut = null;
  try {
    policyOut = await runPolicySummariser(policyJSON);
  } catch (e) {
    policyOut = { error: String(e.message || e) };
  }

  // --- COOKIES ---
  let cookieOut = null;
  try {
    cookieOut = await runCookieAnalyzer(cookieAnalyzerPayload);
  } catch (e) {
    cookieOut = { error: String(e.message || e) };
  }

  if (save) showSaveResult(policyOut, cookieOut);

  // --- RENDER ---
  output.innerHTML = `
    <h3>Policy Analysis</h3>
    ${renderPolicyOutput(policyOut)}

    <h3>Cookie Analysis</h3>

    ${renderCookiePolicy(cookieOut)}
  `;
}
document
  .getElementById("openDashboard")
  .addEventListener("click", async () => {
    const { dashboardUrl } = await getSettings();
    chrome.tabs.create({ url: dashboardUrl });
  });
