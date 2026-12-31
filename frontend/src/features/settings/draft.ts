import type { RuntimeSettingsResponse } from "../../api/client";

/** The settings this window saves with its button, as they are now. */
export function editable(s: RuntimeSettingsResponse) {
  return {
    profile_name: s.profile_name ?? "",
    profile_call: s.profile_call ?? "",
    profile_work: s.profile_work ?? "",
    chat_instructions: s.chat_instructions ?? "",
    profile_in_code: s.profile_in_code ?? true,
    second_look: s.second_look ?? true,
    test_after_answer: s.test_after_answer ?? false,
    verify_after_edit: s.verify_after_edit ?? true,
    explore_tool: s.explore_tool ?? true,
    code_craft_review: s.code_craft_review ?? false,
    page_check: s.page_check ?? true,
    browser_tool: s.browser_tool ?? false,
    browser_gpu: s.browser_gpu ?? false,
    rule_check: s.rule_check ?? true,
    verification_level: s.verification_level ?? "balanced",
    repair_max_tries: s.repair_max_tries ?? 0,
    repair_max_minutes: s.repair_max_minutes ?? 0,
    repair_max_cost: s.repair_max_cost ?? 0,
    lmstudio_url: s.lmstudio_url,
    unsloth_url: s.unsloth_url,
    unsloth_api_key: "",
    custom_url: s.custom_url,
    custom_api_key: "",
    soft_token_cap: s.soft_token_cap,
    online_token_cap: s.online_token_cap ?? 0,
    rollover_floor_tokens: s.rollover_floor_tokens,
    max_output_tokens: s.max_output_tokens,
    max_steps_per_turn: s.max_steps_per_turn,
    online_max_steps: s.online_max_steps ?? 60,
    help_when_stuck: s.help_when_stuck ?? true,
    max_skills: s.max_skills,
    rollover_mode: s.rollover_mode,
    auto_rollover_strategy: s.auto_rollover_strategy ?? "archive",
    terminal_mode: s.terminal_mode,
    ignored_notes: s.ignored_notes ?? [],
    check_app_updates: s.check_app_updates,
    keep_read_chats: s.keep_read_chats ?? true,
    keep_read_chats_gb: s.keep_read_chats_gb ?? 4,
    memory_enabled: s.memory_enabled ?? true,
    data_analysis_enabled: s.data_analysis_enabled ?? false,
    voice_speaker: s.voice_speaker ?? "kokoro",
    voice_person: s.voice_person ?? "",
    voice_listener: s.voice_listener ?? "moonshine-tiny",
    voice_language: s.voice_language ?? "",
    voice_speed: s.voice_speed ?? 1.0,
    voice_cues: s.voice_cues ?? true,
    voice_pause_ms: s.voice_pause_ms ?? 1200,
  };
}

export type Draft = ReturnType<typeof editable>;

export type PageProps = { draft: Draft; set: (patch: Partial<Draft>) => void };
