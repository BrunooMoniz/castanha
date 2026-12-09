import QtQuick
import QtTest
import "../../LibraryLogic.js" as Logic
import "../../i18n.js" as I18N

TestCase {
  name: "CommunityUiLogic"

  function test_label_filter_combines_with_query_and_status() {
    var items = [
      {slug: "a", title: "Product sync", when: "2026-12-08", status: "complete", labels: ["product", "roadmap"]},
      {slug: "b", title: "Weekly ops", when: "2026-12-08", status: "pending", labels: ["ops"]},
      {slug: "c", title: "Private 1:1", when: "2026-12-07", status: "complete", labels: ["private"]},
      {slug: "d", title: "Unlabeled note", when: "2026-12-07", status: "complete", labels: []}
    ]
    compare(Logic.filtered(items, "", "all", "").length, 4)
    compare(Logic.filtered(items, "", "all", "product").map(function(m) { return m.slug }), ["a"])
    compare(Logic.filtered(items, "ops", "pending", "ops").map(function(m) { return m.slug }), ["b"])
    compare(Logic.filtered(items, "", "complete", "ops").length, 0)
    compare(Logic.filtered(items, "", "all", "PRODUCT").map(function(m) { return m.slug }), ["a"])
  }

  function test_label_catalog_lookup_and_semantic_colors() {
    var catalog = [
      {id: "product", name: "Produto", color: "blue"},
      {id: "private", name: "Privado", color: "red"}
    ]
    var resolved = Logic.meetingLabelObjects(["product", "unknown", "private"], catalog)
    compare(resolved.length, 2)
    compare(resolved[0].name, "Produto")
    compare(resolved[1].color, "red")

    var accent = Qt.rgba(0.12, 0.37, 0.88, 1)
    var fg = Qt.rgba(0.17, 0.18, 0.19, 1)
    var warn = Qt.rgba(0.60, 0.39, 0.0, 1)
    var urg = Qt.rgba(0.81, 0.21, 0.16, 1)
    for (var i = 0; i < Logic.LABEL_COLOR_TOKENS.length; i++) {
      var token = Logic.LABEL_COLOR_TOKENS[i]
      var lightColor = Logic.labelColor(token, accent, fg, warn, urg, false)
      var darkColor = Logic.labelColor(token, accent, fg, warn, urg, true)
      verify(lightColor !== undefined && darkColor !== undefined, "token " + token)
    }
  }

  function test_access_preview_follows_deny_first_and_unlabeled_rules() {
    var meetings = [
      {slug: "m1", labels: ["product"]},
      {slug: "m2", labels: ["product", "private"]},
      {slug: "m3", labels: ["ops"]},
      {slug: "m4", labels: []}
    ]
    var allowProfile = {mode: "allow", allowed_labels: ["product"], denied_labels: ["private"], include_unlabeled: false}
    var countsAllow = Logic.previewAccessCounts(meetings, allowProfile)
    compare(countsAllow.total, 4)
    compare(countsAllow.allowed, 1)
    compare(countsAllow.blocked, 3)

    var allExcept = {mode: "all_except", allowed_labels: [], denied_labels: ["private"], include_unlabeled: true}
    var countsAll = Logic.previewAccessCounts(meetings, allExcept)
    compare(countsAll.allowed, 3)
    compare(countsAll.blocked, 1)

    var failClosed = {mode: "invalid", allowed_labels: ["product"], denied_labels: [], include_unlabeled: true}
    compare(Logic.previewAccessCounts(meetings, failClosed).allowed, 0)
    compare(Logic.profileCliCommand("assistant-prod"), "castanha notes --profile assistant-prod --json")
    compare(Logic.profileCliCommand(""), "")
  }

  function test_settings_payload_builders_preserve_saved_secrets_and_honor_clear() {
    var tKeep = Logic.buildTranscriptionPayload({
      provider: "openai_compatible",
      language: "pt",
      openai_base_url: "https://api.openai.com/v1",
      openai_model: "whisper-1",
      openai_api_key: "",
      clear_openai_api_key: false
    })
    compare(tKeep.provider, "openai_compatible")
    verify(!("openai_api_key" in tKeep))
    verify(!("clear_openai_api_key" in tKeep))

    var tClear = Logic.buildTranscriptionPayload({
      provider: "openai_compatible",
      openai_base_url: "https://api.openai.com/v1",
      openai_model: "whisper-1",
      openai_api_key: "sk-ignored",
      clear_openai_api_key: true
    })
    compare(tClear.clear_openai_api_key, true)
    verify(!("openai_api_key" in tClear))

    var tLocal = Logic.buildTranscriptionPayload({
      provider: "local_whisper",
      local_backend: "http",
      local_model: "small",
      local_base_url: "http://127.0.0.1:8080/v1"
    })
    compare(tLocal.local_backend, "http")
    compare(tLocal.local_base_url, "http://127.0.0.1:8080/v1")

    var lAnth = Logic.buildLlmPayload({
      provider: "anthropic",
      anthropic_base_url: "https://api.anthropic.com",
      anthropic_model: "claude-sonnet-4-20250514",
      anthropic_api_key: "sk-ant-demo"
    })
    compare(lAnth.anthropic_api_key, "sk-ant-demo")

    var zKeep = Logic.buildZinomPayload({enabled: false, endpoint: "", token: "", clear_token: false, calendar_zinom_enabled: false})
    compare(zKeep.enabled, false)
    verify(!("token" in zKeep))
  }

  function test_i18n_community_keys_exist_in_pt_and_en() {
    var keys = [
      "btn.settings", "btn.configure_models", "setup.banner_body",
      "settings.transcription", "settings.llm", "settings.key_saved_placeholder",
      "settings.key_will_clear",
      "labels.manage", "labels.all", "labels.created",
      "access.title", "access.mode_allow", "access.mode_all_except",
      "access.saved_ok", "access.deleted_ok"
    ]
    for (var i = 0; i < keys.length; i++) {
      var pt = I18N.t(keys[i], "pt")
      var en = I18N.t(keys[i], "en")
      verify(pt !== keys[i] && pt.length > 0, "missing pt for " + keys[i])
      verify(en !== keys[i] && en.length > 0, "missing en for " + keys[i])
    }
  }
}
