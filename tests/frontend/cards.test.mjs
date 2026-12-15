// Run the bundled cards in a real browser against an in-memory Home Assistant fixture.
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const bundle = fileURLToPath(new URL(
  "../../custom_components/mahlkoenig_e64_ws/frontend/mahlkoenig-e64-ws-cards.js",
  import.meta.url,
));
let browser;

before(async () => {
  browser = await chromium.launch(
    process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : { channel: "chrome" },
  );
});
after(async () => browser?.close());

async function dashboard(t, type = "gbs") {
  const page = await browser.newPage({ viewport: { width: 640, height: 900 } });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  page.setDefaultTimeout(5000);
  await page.route("**/*", (route) => route.abort());
  await page.addScriptTag({ path: bundle });
  await page.evaluate((type) => {
    document.body.style.zoom = "200%";
    window.actions = [];
    window.overview = {
      entry_id: "bar",
      device_name: "Bar grinder",
      paths: { gbs_enabled: true, gbs_server_running: true },
      gbs: { phase: "idle" },
    };
    window.hass = {
      states: { "sensor.other_dose": { state: "45" } },
      entities: {
        "sensor.other_dose": {
          config_entry_id: "other", platform: "mahlkoenig_e64_ws", translation_key: "dose_weight",
        },
      },
      async callWS(msg) {
        if (msg.type.endsWith("/gbs_report_shot")) {
          window.actions.push(msg);
          return { ...msg, in_grinder_range: true };
        }
        if (msg.type.endsWith("/get_recipes")) return { recipes: [{ name: "Espresso" }] };
        if (msg.type.endsWith("/get_grind_history")) {
          return { source: "local_db", items: [{ dose_g: 18, grind_setting_um: 123 }] };
        }
        return window.overview;
      },
      async callService(domain, service, data) {
        window.actions.push({ domain, service, ...data });
      },
    };
    const card = document.createElement("mahlkoenig-e64-ws-" + type + "-card");
    window.card = document.body.appendChild(card);
    card.setConfig({});
    card.hass = window.hass;
  }, type);
  return page;
}

test("manual entry survives refresh, validates input and acts on the displayed grinder", async (t) => {
  const page = await dashboard(t);
  const time = page.getByLabel("Time (s)");
  const weight = page.getByLabel("Yield (g)");
  const send = page.getByRole("button", { name: "Send to E64 WS" });
  await page.keyboard.press("Tab");
  assert.equal(await time.evaluate((el) => el.matches(":focus-visible") && getComputedStyle(el).outlineStyle), "solid");
  await time.fill("27.5");
  await page.evaluate(() => window.card._fetch());
  await page.keyboard.press("Tab");
  assert.equal(await weight.evaluate((el) => el.matches(":focus")), true);
  for (const invalid of ["", "-2", "501"]) {
    await weight.fill(invalid);
    await send.click();
    assert.deepEqual(await page.evaluate(() => window.actions), []);
  }
  await weight.fill("36.2");
  await page.evaluate(() => window.card._fetch());
  await send.click();
  assert.equal(await page.getByRole("status").innerText(), "Reported 27.5 s / 36.2 g");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Space");
  assert.deepEqual(await page.evaluate(() => window.actions), [
    { type: "mahlkoenig_e64_ws/gbs_report_shot", entry_id: "bar", duration_s: 27.5, weight_g: 36.2, aborted: false },
    { domain: "mahlkoenig_e64_ws", service: "arm_shot", entry_id: "bar" },
    { domain: "mahlkoenig_e64_ws", service: "abort_shot", entry_id: "bar" },
  ]);
  assert.equal(await page.locator("ha-card").evaluate((el) => el.scrollWidth <= el.clientWidth), true);
});

test("MARO pause, outage and recovery update during manual entry without a grinder change", async (t) => {
  const page = await dashboard(t);
  const updateCloud = async (status, state) => {
    await page.evaluate(({ status, state }) => {
      const id = "binary_sensor.coffee_bar_cloud";
      const { hass, overview, card } = window;
      if (!hass.entities[id]) {
        hass.entities = {
          ...hass.entities,
          [id]: { platform: "maro_model_1", translation_key: "cloud_available" },
        };
      }
      hass.language = "de-CH";
      hass.states[id] = { state, last_updated: status };
      window.overview = {
        ...overview, maro_auto_sync: true, maro_sync_status: status,
        local_wss: { gbs_predicted_um: 145.2 },
      };
      card.hass = hass;
    }, { status, state });
  };

  await updateCloud("ready_hybrid", "on");
  await page.getByText("Hybrid bereit").waitFor();
  const time = page.getByLabel("Time (s)");
  await time.fill("24.5");
  await updateCloud("maro_cloud_paused", "off");
  await page.getByText("Cloud pausiert").waitFor();
  assert.match(await page.locator("#maro-help").innerText(), /Cloud aktivieren/);
  assert.equal(await page.getByText(/145\.2 µm/).isVisible(), true);
  assert.equal(await page.locator("#maro-switch").innerText(), "ON");
  // The binary sensor stays off while its enabled attribute changes.
  await updateCloud("maro_cloud_unavailable", "off");
  await page.getByText("Cloud nicht erreichbar").waitFor();
  assert.match(await page.locator("#maro-help").innerText(), /Verbindung/);
  assert.equal(await page.getByRole("button", { name: "Send to E64 WS" }).isEnabled(), true);
  assert.equal(await page.locator("ha-card").evaluate((el) => el.scrollWidth <= el.clientWidth), true);
  await updateCloud("ready_cloud", "on");
  await page.getByText("Cloud bereit").waitFor();
  assert.equal(await page.locator("#maro-help").isVisible(), false);
  assert.equal(await time.evaluate((el) => el.matches(":focus")), true);
  assert.equal(await time.inputValue(), "24.5");
  assert.deepEqual(await page.evaluate(() => window.actions), []);
});

test("local firmware, missing MARO and disabled sync stay distinct from the grind prediction", async (t) => {
  const page = await dashboard(t);
  for (const [status, label, help] of [
    ["maro_local_only", "Local only", /2\.2 and 2\.2\.1.*scale/],
    ["maro_cloud_paused", "Cloud paused", /Enable cloud/],
    ["maro_cloud_unavailable", "Cloud unavailable", /connection/],
    ["maro_not_installed", "MARO not installed"],
    ["maro_not_loaded", "MARO not loaded"],
    ["disabled", "Disabled"],
  ]) {
    await page.evaluate(async (status) => {
      window.overview.gbs.maro_sync_status = status;
      window.overview.maro_auto_sync = status !== "disabled";
      window.overview.local_wss = { gbs_predicted_um: 132 };
      await window.card._fetch();
    }, status);
    assert.equal(await page.locator("#maro-hint").innerText(), label);
    assert.equal(await page.getByText(/132\.0 µm/).isVisible(), true);
    const notice = page.locator("#maro-help");
    assert.equal(await notice.isVisible(), Boolean(help));
    if (help) assert.match(await notice.innerText(), help);
  }
  assert.deepEqual(await page.evaluate(() => window.actions), []);
});

test("a missing host, failed listener or unavailable grinder disables the controls", async (t) => {
  const page = await dashboard(t);
  await page.evaluate(async () => {
    window.overview.paths = { gbs_enabled: false, gbs_requires_host: true };
    await window.card._fetch();
  });
  await page.getByText(/Settings → System → Repairs/).waitFor();
  assert.equal(await page.locator("button:enabled, input:enabled").count(), 0);
  await page.evaluate(async () => {
    window.overview.paths = { gbs_enabled: true, gbs_server_running: false, gbs_server_error: "Port busy" };
    await window.card._fetch();
  });
  assert.equal(await page.getByRole("alert").innerText(), "Port busy");
  assert.equal(await page.locator("button:enabled").count(), 0);
  await page.evaluate(async () => {
    window.hass.callWS = async () => { throw new Error("offline"); };
    await window.card._fetch();
  });
  await page.getByText("Grinder unavailable").waitFor();
  assert.equal(await page.locator("button:enabled").count(), 0);
  assert.deepEqual(await page.evaluate(() => window.actions), []);
});

test("late responses and fallback sensors cannot mix two grinders", async (t) => {
  const page = await dashboard(t, "overview");
  const text = () => page.locator("ha-card").innerText();
  assert.doesNotMatch(await text(), /45\.0 g/);
  await page.evaluate(async () => {
    let finish;
    window.hass.callWS = ({ entry_id }) => entry_id === "slow"
      ? new Promise((resolve) => { finish = resolve; })
      : Promise.resolve({ entry_id, device_name: "New grinder" });
    window.card.setConfig({ entry_id: "slow" });
    window.card.setConfig({ entry_id: "new" });
    finish({ entry_id: "slow", device_name: "Old grinder" });
  });
  assert.match(await text(), /New grinder/);
  assert.doesNotMatch(await text(), /Old grinder/);
});

test("history and recipes render local and cloud results", async (t) => {
  const history = await dashboard(t, "history");
  assert.match(await history.locator("ha-card").innerText(), /123/);
  assert.equal(
    await history.locator("td").first().evaluate((cell) =>
      getComputedStyle(cell).color === getComputedStyle(cell.closest("ha-card")).color),
    true,
  );
  const recipes = await dashboard(t, "recipes");
  assert.match(await recipes.locator("ha-card").innerText(), /Espresso/);
});

test("cloud indices start at zero, independently of the selected local recipe", async (t) => {
  const page = await dashboard(t, "recipes");
  await page.evaluate(async () => {
    window.hass.callWS = async () => ({
      recipes: [
        { name: "Single", cloud_recipe_id: 101 },
        { name: "Double", cloud_recipe_id: 102 },
        { name: "Unassigned", cloud_recipe_id: 103, mode: "GbW" },
        { name: "No ID" },
      ],
      slots: [
        { cloud_recipe_id: 101, slot: 0 },
        { cloud_recipe_id: "102", slot: "1" },
        { cloud_recipe_id: 103, slot: null },
        { cloud_recipe_id: 103, slot: -1 },
        { cloud_recipe_id: 103, slot: false },
        { cloud_recipe_id: 103, slot: "" },
        { slot: 2 },
      ],
      local_recipes: [{ slot: 1, type: "Local", active: true, selected: true }],
    });
    await window.card._fetch();
  });
  const badge = (text) => page.locator(".rec").filter({ hasText: text }).locator(".pill").innerText();
  assert.equal(await badge("Slot 1 · Local"), "Selected");
  assert.equal(await badge("Single"), "Slot 1 (Sync 0)");
  assert.equal(await badge("Double"), "Slot 2 (Sync 1)");
  assert.equal(await badge("Unassigned"), "GbW");
  assert.equal(await badge("No ID"), "Cloud");
  await page.evaluate(async () => {
    window.hass.callWS = async () => ({
      recipes: [{ name: "Shared", cloud_recipe_id: 101 }],
      slots: [10, 2, 2].map(slot => ({ cloud_recipe_id: 101, slot })),
    });
    await window.card._fetch();
  });
  assert.deepEqual(await page.locator(".rec .pill").allTextContents(), [
    "Slot 3 (Sync 2)", "Slot 11 (Sync 10)",
  ]);
  assert.equal(await page.locator("ha-card").evaluate((el) => el.scrollWidth <= el.clientWidth), true);
  assert.deepEqual(await page.evaluate(() => window.actions), []);
});

test("arming in HA and a grinder start remain distinct during manual entry", async (t) => {
  const page = await dashboard(t);
  const arm = page.getByRole("button", { name: "Arm locally" });
  assert.match(await arm.getAttribute("aria-describedby") || "", /arm-help/);
  assert.match(await page.locator("#arm-help").innerText(), /E64 WS.*dial/);
  await page.evaluate(() => {
    window.overview.gbs = { phase: "running", start_source: "home_assistant" };
  });
  await arm.click();
  await page.getByText("Armed in Home Assistant", { exact: true }).waitFor();
  const time = page.getByLabel("Time (s)");
  await time.fill("26.5");
  await page.evaluate(async () => {
    window.hass.language = "de-CH";
    window.overview.gbs = { phase: "running", start_source: "grinder" };
    await window.card._fetch();
  });
  assert.equal(await page.getByText("Start von der Mühle", { exact: true }).isVisible(), true);
  assert.match(await page.locator("#arm-help").innerText(), /Drehknopf/);
  assert.equal(await time.evaluate((el) => el.matches(":focus")), true);
  assert.equal(await time.inputValue(), "26.5");
  await page.evaluate(async () => {
    window.overview.gbs = { phase: "running" };
    await window.card._fetch();
  });
  assert.equal(await page.locator("#gbs-phase").innerText(), "GbS-Timer läuft");
  assert.deepEqual(await page.evaluate(() => window.actions), [
    { domain: "mahlkoenig_e64_ws", service: "arm_shot", entry_id: "bar" },
  ]);
});
