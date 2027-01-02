/** Settings mixin: integrations — mcp, skills, voice, email */
(function (root) {
    "use strict";
    // Text built here: the catalog's text in the page's language, else the
    // English given; {name} placeholders filled from vars.
    function _k(key, en, vars) {
        var f = root && root.kazmaT;
        if (typeof f === "function") return f(key, en, vars);
        var s = en;
        if (vars) for (var v in vars) s = s.split("{" + v + "}").join(String(vars[v]));
        return s;
    }
    // The version of the X owner override's warning this page shows (the
    // catalog's settings.xt.override.confirm_*): the server accepts the
    // override only under the words it knows (owner_override.ACKNOWLEDGEMENT_VERSION).
    var X_OVERRIDE_ACKNOWLEDGEMENT = '2026-12-19';
    root.KazmaSettingsMixins = root.KazmaSettingsMixins || {};
    root.KazmaSettingsMixins.integrations = function () {
        return {
        editingMcp: false,
        mcpLinkOpened: false,
        changeMcpServer(name) {
            const s = this.mcpServers.find(row => row.name === name);
            if (!s || s.transport !== 'stdio') return;
            this.newMcpServer = { name, transport: s.transport, working_dir: s.working_dir, auth: s.auth,
                trust: s.trust, env: JSON.stringify(s.env || {}),
                command: (s.template || s.command).map(arg => '"' + String(arg).replace(/["\\]/g, '\\$&') + '"').join(' ') };
            this.editingMcp = true;
            this.showMcpModal = true;
        },

        async allowMcpKey(server) {
            this.testingMcp = server.name;
            try { await startWithMcpKey(server.name, server.command_key, null, true); }
            catch { showToast(_k('mcp.ui.unable_to_start', 'Unable to start server'), 'error'); }
            finally { this.testingMcp = null; }
            await this.loadMcpServers();
        },

        async loadMcpServers() {
            await this._loadList('mcpServers', this._fetch('/api/mcp/servers'),
                loaded => { this.mcpServersLoaded = loaded; });
            if (!this.mcpLinkOpened && this.mcpServersLoaded && this.$root?.dataset?.xQuery) {
                this.mcpLinkOpened = true;
                const edit = new URLSearchParams(this.$root.dataset.xQuery).get('edit');
                if (edit) this.changeMcpServer(edit);
            }
        },

        openAddMcpServer() {
            this.editingMcp = false;
            this.newMcpServer = { name: '', transport: 'stdio', command: '', url: '', env: '' };
            this.showMcpModal = true;
        },

        async saveMcpServer() {
            if (!this.newMcpServer.name) { showToast(_k('settings.int.server_name_is_required', 'Server name is required'), 'error'); return; }
            this.saving = true;
            try {
                const data = { ...this.newMcpServer };
                if (this.editingMcp) data.command = parseCommand(data.command);
                else if (data.command && typeof data.command === 'string') data.command = data.command.split(/\s+/);
                if (data.env && typeof data.env === 'string') {
                    try { data.env = JSON.parse(data.env); }
                    catch { throw new Error(_k('settings.invalid_json_args', 'Invalid JSON arguments')); }
                }
                if (!data.env) data.env = {};
                const saved = await window.kazmaSave('/api/settings/mcp', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify(data),
                });
                if (saved?.error && !saved.name) throw new Error(saved.error);
                this.showMcpModal = false;
                await this.loadMcpServers();
                if (saved?.command_key) await startWithMcpKey(data.name, saved.command_key, () => this.changeMcpServer(data.name));
                else if (saved?.error) showToast(saved.error, 'error');
                else showToast(this.editingMcp ? _k('settings.saved', 'Saved') : _k('settings.int.mcp_server_added', 'MCP server added'), 'success');
            } catch (e) {
                showToast(_k('settings.int.failed_to_add_server', 'Failed to add server: ') + e.message, 'error');
            }
            this.saving = false;
        },

        async deleteMcpServer(name) {
            if (!(await window.kazmaConfirm({
                title: _k('settings.int.remove_mcp_server', 'Remove MCP server'),
                message: _k('settings.int.remove_mcp_message', 'Remove MCP server "{name}"? This cannot be undone.', { name: name }),
                confirmText: _k('settings.int.remove', 'Remove'),
                danger: true,
            }))) return;
            try {
                const resp = await fetch(`/api/settings/mcp/${encodeURIComponent(name)}`, { method: 'DELETE' });
                const body = await resp.json().catch(function() { return {}; });
                if (!resp.ok || body.status === 'error') {
                    showToast(body.message || _k('settings.int.delete_failed_http', 'Delete failed (HTTP {status})', { status: resp.status }), 'error');
                    return;
                }
                await this.loadMcpServers();
                if (body.warning === 'oauth_clear_failed') {
                    showToast(_k('settings.int.mcp_clear_failed', 'Server removed, but its saved sign-in could not be deleted.'), 'error');
                    return;
                }
                showToast(_k('settings.int.server_removed', 'Server removed'), 'success');
            } catch (e) {
                showToast(_k('settings.int.delete_failed', 'Delete failed: ') + e.message, 'error');
            }
        },

        async toggleMcpServer(name, enabled) {
            try {
                // Saved for the next start and applied now: the answer says
                // whether the server runs, and why not.
                const body = await window.kazmaSave(`/api/settings/mcp/${encodeURIComponent(name)}/toggle`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled }),
                });
                if (body && body.command_key) {
                    await startWithMcpKey(name, body.command_key, () => this.changeMcpServer(name));
                } else if (body && body.error) {
                    showToast(enabled
                        ? _k('settings.int.mcp_on_not_running', '{name} is on, but it did not start: {error}', { name: name, error: body.error })
                        : _k('settings.int.mcp_off_still_running', '{name} is off, but it is still running: {error}', { name: name, error: body.error }),
                        'warning');
                } else {
                    showToast(enabled
                        ? _k('settings.int.mcp_on_running', '{name} is on and running', { name: name })
                        : _k('settings.int.mcp_off_stopped', '{name} is off and stopped', { name: name }),
                        'success');
                }
            } catch (e) {
                showToast(_k('settings.int.toggle_failed', 'Toggle failed: ') + e.message, 'error');
            }
            // Reload either way: the list shows what the server actually has.
            await this.loadMcpServers();
        },

        /* The MCP page's Test (POST /api/mcp/servers/{name}/test): Settings had
           a copy that started a workspace-bound server on the literal
           ${KAZMA_ACTIVE_WORKSPACE}, so its Test of the filesystem server
           failed (2026-10-02). */
        async testMcpServer(name) {
            this.testingMcp = name;
            try {
                const resp = await fetch(`/api/mcp/servers/${encodeURIComponent(name)}/test`, { method: 'POST' });
                const result = await resp.json();
                if (result.command_key) {
                    await startWithMcpKey(name, result.command_key, () => this.changeMcpServer(name));
                } else if (result.success) {
                    showToast(window.kazmaCount('settings.int.mcp_tools_found', result.tool_count || 0, { name: name }), 'success');
                } else {
                    // The server's own last stderr line says why it failed.
                    const why = [result.error, (result.stderr || '').trim().split('\n').pop()].filter(Boolean).join(' — ');
                    showToast(`${name}: ${why || resp.status}`, 'error');
                }
            } catch (e) {
                showToast(_k('settings.int.test_failed', 'Test failed: {error}', { error: e.message }), 'error');
            }
            this.testingMcp = null;
        },

        async loadSkills() {
            await this._loadList('skills', this._fetch('/api/skills'),
                loaded => { this.skillsLoaded = loaded; });
        },

        // The Skills page's own routes, by the skill's id. This tab used
        // /api/settings/skills/*, which wrote skills.<name>.enabled -- a key
        // nothing reads -- and "uninstalled" a skill by writing it, built-in
        // ones included (2026-10-01).
        async toggleSkill(skill, enabled) {
            try {
                await window.kazmaSave('/api/skills/toggle', {
                    method: 'POST',
                    body: { skill_id: skill.id, enabled: !!enabled },
                });
                showToast(enabled
                    ? _k('skills.ui.enabled', 'Skill enabled')
                    : _k('skills.ui.disabled', 'Skill disabled'), 'success');
            } catch (e) {
                showToast(_k('settings.int.toggle_failed', 'Toggle failed: ') + e.message, 'error');
            }
            await this.loadSkills();
        },

        async uninstallSkill(skill) {
            if (!(await window.kazmaConfirm({
                title: _k('settings.int.uninstall_skill', 'Uninstall skill'),
                message: _k('settings.int.uninstall_skill_message', 'Uninstall skill "{name}"? This cannot be undone.', { name: skill.name }),
                confirmText: _k('settings.int.uninstall', 'Uninstall'),
                danger: true,
            }))) return;
            try {
                const body = await window.kazmaSave('/api/skills/uninstall', {
                    method: 'POST',
                    body: { skill_id: skill.id },
                });
                // Only "ok" removed something ("not_found" removed nothing).
                if (!body || body.status !== 'ok') {
                    const why = body && body.status === 'not_found'
                        ? _k('skills.ui.reason_not_found', 'this skill is not one Kazma installed. Switch it off instead.')
                        : (body && (body.error || body.status)) || _k('skills.ui.no_answer', 'no answer');
                    showToast(_k('skills.ui.nothing_uninstalled', 'Nothing was uninstalled: {reason}', { reason: why }), 'error');
                } else {
                    showToast(_k('settings.int.skill_uninstalled', 'Skill uninstalled'), 'success');
                }
            } catch (e) {
                showToast(_k('settings.int.uninstall_failed', 'Uninstall failed: ') + e.message, 'error');
            }
            await this.loadSkills();
        },

        get filteredSkills() {
            if (!this.skillFilter) return this.skills;
            const q = window.kazmaSearchFold(this.skillFilter);
            return this.skills.filter(s =>
                window.kazmaSearchFold(s.name).includes(q) ||
                window.kazmaSearchFold(s.description).includes(q)
            );
        },

        /** Another service is chosen: the key in the box is the last one's. */
        onSttProviderChange() {
            this.voiceForm.stt_api_key = '';
            return this.saveVoiceSettings('stt_provider');
        },

        async loadVoiceSettings() {
            if (this.voiceBusy) return;
            this.voiceBusy = true;
            try {
                this._applyVoiceSettings(await this._fetch('/api/settings/voice'), this.voiceBeforeReload);
            } finally {
                this.voiceBusy = false;
            }
        },

        _applyVoiceSettings(cfg, expected) {
            const form = this.voiceForm, fields = Object.keys(form);
            if (!cfg || cfg.ok === false || cfg.status === 'error' ||
                fields.some(key => typeof cfg[key] !== typeof form[key]) ||
                ['stt_api_key', 'livekit_api_key', 'livekit_api_secret'].some(key => !['', '********'].includes(cfg[key]))) {
                this.voiceSaved = null;
                this.voiceBeforeReload = expected;
                return false;
            }
            const previous = this.voiceSaved;
            this.voiceSaved = cfg;
            this.voiceBeforeReload = null;
            // Compare with the submitted value for this field and the last read for
            // every other field. Anything else is still being typed.
            const nextService = expected && form.stt_provider !== expected.stt_provider;
            const changedService = form.stt_provider !== cfg.stt_provider || form.stt_base_url !== cfg.stt_base_url;
            for (const key of fields) {
                if (key === 'stt_api_key' && nextService) continue;
                if (!expected || form[key] === expected[key] || (key === 'stt_api_key' && changedService))
                    form[key] = cfg[key];
            }
            // A picker left on "Custom" stays open while another field is saved.
            if (expected?.stt_language !== cfg.stt_language) this._syncSttLanguageType();
            if (expected?.stt_model !== cfg.stt_model || expected.tts_voice !== cfg.tts_voice) this._syncVoiceTypes();
            if (previous?.stt_provider !== cfg.stt_provider) this.loadSttModels();
            if (previous?.tts_provider !== cfg.tts_provider) this.loadVoiceModels();
            return true;
        },

        /** Sends the value of now, one after another: a switch pressed while a
         *  box is being saved waits its turn. */
        saveVoiceSettings(field) {
            const form = this.voiceForm, patch = { [field]: form[field] };
            if (field === 'stt_api_key') patch.stt_key_for = [form.stt_provider, form.stt_base_url];
            this.voicePending = Promise.resolve(this.voicePending).then(() => this._saveVoiceField(field, patch));
            return this.voicePending;
        },

        async _saveVoiceField(field, patch) {
            const saved = this.voiceSaved;
            // Never sent: Try again shows what is stored.
            if (!saved && this.voiceBeforeReload) this.voiceBeforeReload[field] = patch[field];
            if (!saved || this.voiceBusy || patch[field] === saved[field]) return;
            const expected = { ...saved, [field]: patch[field] };
            if (field === 'stt_provider') expected.stt_api_key = '';
            this.voiceBusy = true;
            let reply, committed = false;
            try {
                reply = await window.kazmaSave('/api/settings/voice', {
                    method: 'PUT', body: patch,
                    signal: window.AbortSignal?.timeout?.(8000),
                });
            } catch (e) {
                if (e.body && !e.body.saved) {
                    this._applyVoiceSettings(saved, expected);
                    showToast(_k('settings.int.failed_to_save_voice_settings', 'Failed to save voice settings: ') + e.message, 'error');
                    return;
                }
                committed = e.body?.saved;
            } finally {
                this.voiceBusy = false;
            }
            const loaded = this._applyVoiceSettings(reply, expected);
            if (loaded || committed) showToast(_k('settings.int.voice_settings_saved', 'Voice settings saved'), 'success');
            else showToast(_k('settings.voice_save_unknown', 'It’s unclear whether the change was saved. Checking the voice settings again.'), 'error');
            if (!loaded) await this.loadVoiceSettings();
        },

        async loadVoiceModels() {
            const provider = this.voiceForm.tts_provider || 'edgetts';
            this.voiceModelsLoaded = false;
            this.voiceModels = [];
            await this._loadList('voiceModels', this._fetch(`/api/voice/voices?provider=${provider}`),
                loaded => { this.voiceModelsLoaded = loaded; });
            if (!this.voiceModelsLoaded || provider !== (this.voiceForm.tts_provider || 'edgetts')) return;
            this._syncVoiceTypes();
        },

        _syncVoiceTypes() {
            const model = this.voiceForm.stt_model;
            this.sttModelType = this.sttModelOptions.some(m => m.id === model) ? model : 'custom';
            const cur = String(this.voiceForm.tts_voice || '').toLowerCase();
            if (cur === 'auto') {
                this.ttsVoiceType = 'auto';
            } else if (this.voiceModels.includes(this.voiceForm.tts_voice)) {
                this.ttsVoiceType = this.voiceForm.tts_voice;
            } else {
                this.ttsVoiceType = 'custom';
            }
        },

        _normalizeSttModels(raw) {
            var list = Array.isArray(raw) ? raw : [];
            var out = [];
            var seen = {};
            list.forEach(function (m) {
                var id = '';
                var shown = '';
                if (m && typeof m === 'object') {
                    id = String(m.id || m.model || m.name || '').trim();
                    shown = String(m.label || id).trim();
                } else {
                    id = String(m || '').trim();
                    shown = id;
                }
                if (!id || seen[id]) return;
                seen[id] = true;
                out.push({ id: id, label: shown });
            });
            return out;
        },

        _sttFallbackModels(provider) {
            var p = (provider || 'openai').toLowerCase();
            var map = {
                openai: [{ id: 'gpt-transcribe', label: 'gpt-transcribe' }],
                groq: [
                    { id: 'whisper-large-v3', label: 'whisper-large-v3' },
                    { id: 'whisper-large-v3-turbo', label: 'whisper-large-v3-turbo' },
                    { id: 'distil-whisper-large-v3-en', label: 'distil-whisper-large-v3-en' },
                ],
                nvidia: [
                    { id: 'openai/whisper-large-v3', label: 'Whisper Large v3 (NIM)' },
                    { id: 'whisper-large-v3', label: 'whisper-large-v3' },
                    { id: 'nvidia/parakeet-ctc-1.1b-en-us', label: 'Parakeet CTC 1.1B (EN)' },
                ],
                'faster-whisper': [
                    { id: 'tiny', label: 'tiny' },
                    { id: 'base', label: 'base' },
                    { id: 'small', label: 'small' },
                    { id: 'medium', label: 'medium' },
                    { id: 'large-v3', label: 'large-v3' },
                ],
                cohere: [
                    { id: 'cohere-transcribe-03-2026', label: 'cohere-transcribe-03-2026' },
                    { id: 'cohere-transcribe-arabic-07-2026', label: 'cohere-transcribe-arabic-07-2026' },
                ],
            };
            return map[p] || [{ id: 'default', label: 'default' }];
        },

        /** The speech providers offered, and a saved one its maker stopped
         *  (shown as saved and disabled: Settings says who reads instead). */
        ttsProviderChoices() {
            var list = (this.voiceProviders.tts || []).slice();
            var saved = this.voiceForm.tts_provider;
            if (saved && (this.voiceProviders.tts_instead || {})[saved] && list.indexOf(saved) === -1) list.push(saved);
            return list;
        },

        async loadSttModels() {
            var provider = this.voiceForm.stt_provider || 'openai';
            this.sttModelsLoading = true;
            // Show fallback immediately so the dropdown is never empty
            this.sttModelOptions = this._sttFallbackModels(provider);
            try {
                var url = '/api/voice/stt-models?provider=' + encodeURIComponent(provider);
                var resp = await fetch(url, { credentials: 'same-origin' });
                if (resp.ok) {
                    var models = await resp.json();
                    if (provider !== this.voiceForm.stt_provider) return;
                    var normalized = this._normalizeSttModels(models);
                    if (normalized.length) {
                        this.sttModelOptions = normalized;
                    }
                    this.sttModelsLoaded = true;
                } else {
                    console.warn('[Settings] STT models HTTP', resp.status, '— using fallback for', provider);
                }
            } catch (e) {
                console.error('[Settings] Failed to load STT models:', e);
                this.sttModelOptions = this._sttFallbackModels(provider);
            } finally {
                this._syncVoiceTypes();
                this.sttModelsLoading = false;
            }
        },

        onSttModelTypeChange() {
            if (this.sttModelType !== 'custom') {
                this.voiceForm.stt_model = this.sttModelType;
                return this.saveVoiceSettings('stt_model');
            }
        },

        _sttLanguageCodes() {
            return [
                'auto', 'ar', 'en', 'fr', 'de', 'es', 'it', 'pt', 'ru',
                'tr', 'zh', 'ja', 'ko', 'hi', 'fa', 'ur', 'nl', 'pl', 'sv',
            ];
        },

        _syncSttLanguageType() {
            var code = String(this.voiceForm.stt_language || 'auto').trim().toLowerCase();
            if (!code) code = 'auto';
            this.sttLanguageType = this._sttLanguageCodes().indexOf(code) !== -1 ? code : 'custom';
        },

        onSttLanguageTypeChange() {
            if (this.sttLanguageType !== 'custom') {
                this.voiceForm.stt_language = this.sttLanguageType;
                return this.saveVoiceSettings('stt_language');
            }
        },

        onTtsVoiceTypeChange() {
            if (this.ttsVoiceType !== 'custom') {
                this.voiceForm.tts_voice = this.ttsVoiceType;
                return this.saveVoiceSettings('tts_voice');
            }
        },

        /** Voices whose locale tag starts with `prefix` (e.g. 'ar-', 'en-').
         *  edge-tts names every voice `<lang>-<REGION>-<Name>Neural`, which is
         *  what makes a per-language pick possible at all; providers whose
         *  voices are not locale-named return nothing here and the dropdown
         *  falls back to its Default entry. */
        _voicesForLang(prefix) {
            return (this.voiceModels || []).filter(function(v) {
                return typeof v === 'string' && v.toLowerCase().indexOf(prefix) === 0;
            });
        },
        // METHODS, not getters. `settingsApp()` composes its parts with
        // Object.assign, which INVOKES a getter on the source and copies the
        // resulting value — so a getter here is evaluated once, while
        // voiceModels is still [], and freezes as an empty array forever.
        arabicVoices() { return this._voicesForLang('ar-'); },
        latinVoices() { return this._voicesForLang('en-'); },

        async loadEmailStatus() {
            this.emailLoading = true;
            try {
                // OAuth callback toast (?email_oauth=ok|error / ?calendar_oauth=)
                try {
                    const url = new URL(window.location.href);
                    const oauth = url.searchParams.get('email_oauth');
                    const calOauth = url.searchParams.get('calendar_oauth');
                    if (oauth === 'ok') {
                        const prov = url.searchParams.get('provider') || 'email';
                        const em = url.searchParams.get('email') || '';
                        const cal = url.searchParams.get('calendar');
                        const acct = url.searchParams.get('account') || '';
                        let msg = acct
                            ? _k('settings.int.email_account_connected', 'Account “{name}” connected', { name: acct })
                            : prov === 'gmail'
                                ? _k('settings.int.gmail_connected', 'Gmail connected')
                                : _k('settings.int.microsoft_connected', 'Microsoft connected');
                        if (em) msg += _k('settings.int.as_account', ' as {email}', { email: em });
                        if (prov === 'gmail' && cal === '0' && !acct) {
                            msg += _k('settings.int.calendar_not_granted', ' — Calendar was not granted; use Connect Google Calendar');
                        }
                        showToast(msg, 'success');
                        url.searchParams.delete('email_oauth');
                        url.searchParams.delete('provider');
                        url.searchParams.delete('email');
                        url.searchParams.delete('msg');
                        url.searchParams.delete('calendar');
                        url.searchParams.delete('account');
                        history.replaceState(null, '', url.pathname + url.search + url.hash);
                    } else if (oauth === 'error') {
                        // A refused callback names a code (oauth_attempts):
                        // worded here, in the page's language.
                        const why = window.kazmaSignInFailed(url.searchParams.get('reason'), url.searchParams.get('msg') || 'unknown');
                        showToast(_k('settings.int.oauth_failed', 'OAuth failed: ') + why, 'error');
                        url.searchParams.delete('email_oauth');
                        url.searchParams.delete('msg');
                        url.searchParams.delete('reason');
                        history.replaceState(null, '', url.pathname + url.search + url.hash);
                    }
                    if (calOauth === 'ok') {
                        const em = url.searchParams.get('email') || '';
                        const done = url.searchParams.get('provider') === 'outlook'
                            ? _k('settings.int.outlook_calendar_connected', 'Outlook Calendar connected')
                            : _k('settings.int.gcal_connected', 'Google Calendar connected');
                        showToast(done + (em ? _k('settings.int.as_account', ' as {email}', { email: em }) : ''), 'success');
                        url.searchParams.delete('calendar_oauth');
                        url.searchParams.delete('provider');
                        url.searchParams.delete('email');
                        url.searchParams.delete('msg');
                        history.replaceState(null, '', url.pathname + url.search + url.hash);
                    } else if (calOauth === 'error') {
                        const why = window.kazmaSignInFailed(url.searchParams.get('reason'), url.searchParams.get('msg') || 'unknown');
                        showToast(_k('settings.int.calendar_oauth_failed', 'Calendar OAuth failed: ') + why, 'error');
                        url.searchParams.delete('calendar_oauth');
                        url.searchParams.delete('msg');
                        url.searchParams.delete('reason');
                        history.replaceState(null, '', url.pathname + url.search + url.hash);
                    }
                } catch (e) { /* ignore */ }

                const data = await this._fetch('/api/email/status');
                if (data && !data.error) {
                    Object.assign(this.emailStatus, data);
                    if (data.gmail_address) this.emailGmail.address = data.gmail_address;
                    if (data.microsoft_address) this.emailMsProtocol.address = data.microsoft_address;
                    if (data.ms_tenant_id) this.emailMs.tenant_id = data.ms_tenant_id;
                    // Sync mode tabs to active auth
                    const gm = data.gmail_auth_mode || 'none';
                    if (gm === 'imap' || gm === 'pop' || gm === 'oauth') this.emailGmailMode = gm;
                    else if (gm === 'app_password') this.emailGmailMode = 'imap';
                    const mm = data.microsoft_auth_mode || 'none';
                    if (mm === 'imap' || mm === 'pop' || mm === 'oauth') this.emailMsMode = mm;
                }
                await this.loadEmailAccounts();
                const cal = await this._fetch('/api/calendar/status');
                if (cal && !cal.error) Object.assign(this.calendarStatus, cal);
            } finally {
                this.emailLoading = false;
            }
        },

        // ── Other accounts (more mailboxes than the main two) ──────────
        // Each signs in on its own, under a short name chat uses ("check my
        // work inbox"); its tokens are kept under that name only.

        async loadEmailAccounts() {
            await this._loadList('emailAccounts', this._fetch('/api/email/accounts'),
                loaded => { this.emailAccountsLoaded = loaded; }, data => data.accounts);
        },

        otherEmailAccounts() {
            return (this.emailAccounts || []).filter((a) => a.source !== 'main' || a.type === 'imap' || a.type === 'pop');
        },

        emailAccountKind(type) {
            const names = { gmail: 'Gmail', microsoft: 'Microsoft', imap: 'IMAP', pop: 'POP' };
            return names[type] || type || '—';
        },

        emailAccountAuth(a) {
            if (a.auth === 'oauth') return _k('settings.email_account_signed_in', 'Signed in');
            if (a.auth === 'password') return _k('settings.email_account_app_password', 'Password');
            return _k('settings.email_account_incomplete', 'Sign-in incomplete');
        },

        /* The name a new account is known by in chat. A free default is
           offered ("gmail-2"); letters, digits and hyphens only. */
        async _askAccountName(kind) {
            const taken = new Set((this.emailAccounts || []).map((a) => a.alias));
            const stem = kind === 'microsoft' ? 'outlook' : 'gmail';
            let n = 2;
            while (taken.has(stem + '-' + n)) n += 1;
            const name = await window.kazmaPrompt({
                title: kind === 'microsoft'
                    ? _k('settings.email_account_name_title_microsoft', 'Add a Microsoft account')
                    : _k('settings.email_account_name_title_google', 'Add a Google account'),
                message: _k('settings.email_account_name_prompt', 'A short name for this account, used in chat (for example: work, personal). Letters a–z, digits and hyphens.'),
                defaultValue: stem + '-' + n,
                confirmText: _k('settings.email_account_continue', 'Continue to sign in'),
            });
            if (name == null) return null;
            const clean = String(name).trim().toLowerCase().replace(/[\s_]+/g, '-').replace(/[^a-z0-9-]/g, '');
            if (!clean) {
                showToast(_k('settings.int.email_account_bad_name', 'Name the account with letters a–z, digits and hyphens.'), 'error');
                return null;
            }
            return clean;
        },

        /* Start an OAuth sign-in in THIS tab (auth-guard.js kazmaStartSignIn:
           a POST, then the provider's page; the callback sends the browser
           back to Settings). *say* words a start that did not go. */
        async _signIn(url, body, say, fallback) {
            this.emailSaving = true;
            try {
                const data = await window.kazmaStartSignIn(url, body);
                if (data.ok) return;  // on the way to the provider
                showToast(say(window.kazmaSignInProblem(data, fallback || ('HTTP ' + data.status))), 'error');
            } catch (e) {
                showToast(say(e.message), 'error');
            }
            this.emailSaving = false;
        },

        async _startAccountSignIn(kind, alias) {
            const url = kind === 'microsoft'
                ? '/api/email/oauth/microsoft/start'
                : '/api/email/oauth/gmail/start';
            await this._signIn(url, { account: alias },
                (error) => _k('settings.int.email_account_failed', 'Could not add the account: {error}', { error }));
        },

        async addGoogleAccount() {
            const alias = await this._askAccountName('gmail');
            if (alias) await this._startAccountSignIn('gmail', alias);
        },

        async addMicrosoftAccount() {
            if ((this.emailMs.client_id || '').trim()) await this.saveMsClient();
            const alias = await this._askAccountName('microsoft');
            if (alias) await this._startAccountSignIn('microsoft', alias);
        },

        async reconnectEmailAccount(a) {
            if (!a || !a.alias) return;
            await this._startAccountSignIn(a.type === 'microsoft' ? 'microsoft' : 'gmail', a.alias);
        },

        /* A Microsoft account by code, for an Azure app registered for the
           device code only (Microsoft refuses the redirect). */
        async addMicrosoftAccountWithCode() {
            const alias = await this._askAccountName('microsoft');
            if (!alias) return;
            this._stopAccountMsPoll();
            try {
                const resp = await fetch('/api/email/oauth/microsoft/device/start', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify({ account: alias }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok || !data.device_code) throw new Error(data.error || ('HTTP ' + resp.status));
                this.accountMsDevice = {
                    user_code: data.user_code || '',
                    verification_uri: data.verification_uri_complete || data.verification_uri || 'https://microsoft.com/devicelogin',
                    device_code: data.device_code,
                    alias,
                };
            } catch (e) {
                showToast(_k('settings.int.email_account_failed', 'Could not add the account: {error}', { error: e.message }), 'error');
                return;
            }
            this.accountMsPolling = true;
            const device_code = this.accountMsDevice.device_code;
            this.accountMsPollTimer = setInterval(async () => {
                let data = {};
                try {
                    const resp = await fetch('/api/email/oauth/microsoft/device/poll', {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                        body: JSON.stringify({ device_code }),
                    });
                    data = await resp.json().catch(() => ({}));
                } catch (e) {
                    return;  // network hiccup: keep polling
                }
                if (data.ok && data.status === 'authorized') {
                    this._stopAccountMsPoll();
                    showToast(_k('settings.int.email_account_connected', 'Account “{name}” connected', { name: data.account || alias })
                        + (data.email ? _k('settings.int.as_account', ' as {email}', { email: data.email }) : ''), 'success');
                    await this.loadEmailStatus();
                } else if (data.status === 'failed' || data.status === 'expired') {
                    this._stopAccountMsPoll();
                    showToast(data.error || _k('settings.int.authorization_failed', 'Authorization failed'), 'error');
                }
            }, 5000);
        },

        _stopAccountMsPoll() {
            if (this.accountMsPollTimer) clearInterval(this.accountMsPollTimer);
            this.accountMsPollTimer = null;
            this.accountMsPolling = false;
            this.accountMsDevice = { user_code: '', verification_uri: '', device_code: '', alias: '' };
        },

        /* An account that signs in with a password (an app password for
           Gmail). The server tries the login before keeping it. */
        async addPasswordAccount() {
            const f = this.emailAccountForm;
            const body = {
                alias: (f.alias || '').trim(),
                type: f.type,
                address: (f.address || '').trim(),
                password: f.password || '',
            };
            if (f.type === 'imap' && f.host) body.imap_host = f.host.trim();
            if (f.type === 'pop' && f.host) body.pop_host = f.host.trim();
            if ((f.type === 'imap' || f.type === 'pop') && f.smtp_host) body.smtp_host = f.smtp_host.trim();
            this.emailSaving = true;
            try {
                const resp = await fetch('/api/email/accounts', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify(body),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
                this.emailAccountForm = { open: false, alias: '', type: 'gmail', address: '', password: '', host: '', smtp_host: '' };
                showToast(_k('settings.int.email_account_added', 'Account “{name}” added', { name: (data.account && data.account.alias) || body.alias }), 'success');
            } catch (e) {
                // Never keep the password in the page after a failed try.
                this.emailAccountForm.password = '';
                showToast(_k('settings.int.email_account_failed', 'Could not add the account: {error}', { error: e.message }), 'error');
            } finally {
                this.emailSaving = false;
            }
            await this.loadEmailStatus();
        },

        async removeEmailAccount(a) {
            if (!a || !a.removable) return;
            if (!(await window.kazmaConfirm({
                title: _k('settings.email_account_remove_title', 'Remove account'),
                message: _k('settings.email_account_remove_confirm', 'Remove “{name}” ({address})? Kazma forgets its sign-in and stops using it; the mailbox itself is not touched.', { name: a.alias, address: a.address || '—' }),
                confirmText: _k('settings.email_account_remove', 'Remove'),
                danger: true,
            }))) return;
            this.emailSaving = true;
            try {
                const resp = await fetch('/api/email/accounts/' + encodeURIComponent(a.alias) + '/remove', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'X-Requested-With': 'XMLHttpRequest' },
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
                showToast(_k('settings.int.email_account_removed', 'Account “{name}” removed', { name: a.alias }), 'success');
            } catch (e) {
                showToast(_k('settings.int.disconnect_failed', 'Disconnect failed: ') + e.message, 'error');
            } finally {
                this.emailSaving = false;
            }
            await this.loadEmailStatus();
        },

        async saveGmailProtocol(protocol) {
            const address = (this.emailGmail.address || '').trim();
            const password = (this.emailGmail.app_password || '').trim();
            if (!address || !password) {
                showToast(window.t ? t('settings.email_gmail_required') : 'Email and app password required', 'error');
                return;
            }
            this.emailSaving = true;
            try {
                const resp = await fetch('/api/email/protocol/connect', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify({
                        provider: 'gmail',
                        protocol: protocol === 'pop' ? 'pop' : 'imap',
                        address,
                        password,
                    }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
                this.emailGmail.app_password = '';
                this.emailGmailMode = protocol === 'pop' ? 'pop' : 'imap';
                showToast(data.message || _k('settings.int.gmail_protocol_connected', 'Gmail {protocol} connected', { protocol: protocol.toUpperCase() }), 'success');
                await this.loadEmailStatus();
            } catch (e) {
                showToast(_k('settings.int.protocol_failed', '{provider} {protocol} failed: {error}', { provider: 'Gmail', protocol: protocol, error: e.message }), 'error');
            } finally {
                this.emailSaving = false;
            }
        },

        async saveMsProtocol(protocol) {
            const address = (this.emailMsProtocol.address || '').trim();
            const password = (this.emailMsProtocol.password || '').trim();
            if (!address || !password) {
                showToast(window.t ? t('settings.email_ms_protocol_required') : 'Email and password required', 'error');
                return;
            }
            this.emailSaving = true;
            try {
                const resp = await fetch('/api/email/protocol/connect', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify({
                        provider: 'microsoft',
                        protocol: protocol === 'pop' ? 'pop' : 'imap',
                        address,
                        password,
                    }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
                this.emailMsProtocol.password = '';
                this.emailMsMode = protocol === 'pop' ? 'pop' : 'imap';
                showToast(data.message || _k('settings.int.microsoft_protocol_connected', 'Microsoft {protocol} connected', { protocol: protocol.toUpperCase() }), 'success');
                await this.loadEmailStatus();
            } catch (e) {
                showToast(_k('settings.int.protocol_failed', '{provider} {protocol} failed: {error}', { provider: 'Microsoft', protocol: protocol, error: e.message }), 'error');
            } finally {
                this.emailSaving = false;
            }
        },

        async saveGmailOAuthClient() {
            const client_id = (this.emailGmailOAuth.client_id || '').trim();
            const client_secret = (this.emailGmailOAuth.client_secret || '').trim();
            if (!client_id || !client_secret) {
                showToast(window.t ? t('settings.email_gmail_oauth_client_required') : 'Google Client ID and secret required', 'error');
                return;
            }
            this.emailSaving = true;
            try {
                const resp = await fetch('/api/email/oauth/gmail/client', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify({ client_id, client_secret }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
                this.emailGmailOAuth.client_secret = '';
                showToast(data.message || _k('settings.int.google_oauth_client_saved', 'Google OAuth client saved'), 'success');
                await this.loadEmailStatus();
            } catch (e) {
                showToast(_k('settings.int.save_failed', 'Save failed: ') + e.message, 'error');
            } finally {
                this.emailSaving = false;
            }
        },

        async connectGmailOAuth() {
            const formId = (this.emailGmailOAuth.client_id || '').trim();
            const formSecret = (this.emailGmailOAuth.client_secret || '').trim();
            // Always save when both fields present (refresh after restart)
            if (formId && formSecret) {
                await this.saveGmailOAuthClient();
            } else if (!this.emailStatus.gmail_oauth_client_set) {
                showToast(
                    window.t
                        ? t('settings.email_gmail_oauth_client_required')
                        : 'Paste Google OAuth Client ID + secret, click Save OAuth client, then Connect.',
                    'error'
                );
                return;
            } else if (formId && !formSecret) {
                // Client ID typed again but secret blank — need both to re-save
                showToast(
                    window.t
                        ? t('settings.email_gmail_oauth_secret_again')
                        : 'Re-enter Client secret (or leave both fields empty if already saved).',
                    'error'
                );
                return;
            }
            await this._signIn('/api/email/oauth/gmail/start', {},
                (error) => _k('settings.int.gmail_oauth_failed', 'Gmail OAuth failed: ') + error,
                _k('settings.int.could_not_start_google_oauth', 'Could not start Google OAuth (is Client ID/secret saved?)'));
        },

        async connectMicrosoftOAuth() {
            if ((this.emailMs.client_id || '').trim()) {
                await this.saveMsClient();
            }
            await this._signIn('/api/email/oauth/microsoft/start', {},
                (error) => _k('settings.int.microsoft_oauth_failed', 'Microsoft OAuth failed: ') + error,
                _k('settings.int.could_not_start_microsoft_oauth', 'Could not start Microsoft OAuth'));
        },

        async saveGmail() {
            const address = (this.emailGmail.address || '').trim();
            const app_password = (this.emailGmail.app_password || '').trim();
            if (!address || !app_password) {
                showToast(window.t ? t('settings.email_gmail_required') : 'Email and app password required', 'error');
                return;
            }
            this.emailSaving = true;
            try {
                const resp = await fetch('/api/email/gmail/connect', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify({ address, app_password }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok) {
                    throw new Error(data.error || ('HTTP ' + resp.status));
                }
                this.emailGmail.app_password = '';
                showToast(data.message || _k('settings.int.gmail_connected', 'Gmail connected'), 'success');
                await this.loadEmailStatus();
            } catch (e) {
                showToast(_k('settings.int.gmail_connect_failed', 'Gmail connect failed: ') + e.message, 'error');
            } finally {
                this.emailSaving = false;
            }
        },

        async connectCalendarOAuth() {
            if (!this.emailStatus.gmail_oauth_client_set && !this.calendarStatus.google_oauth_client_set) {
                showToast(
                    window.t
                        ? t('settings.email_gmail_oauth_client_required')
                        : 'Paste Google OAuth Client ID + secret on the Gmail card first, then Connect Calendar.',
                    'error'
                );
                return;
            }
            await this._signIn('/api/calendar/oauth/google/start', {},
                (error) => _k('settings.int.calendar_oauth_failed', 'Calendar OAuth failed: ') + error,
                _k('settings.int.could_not_start_google_calendar', 'Could not start Google Calendar OAuth'));
        },

        async disconnectGoogleCalendar() {
            await this._disconnectCalendar({
                url: '/api/calendar/oauth/google/disconnect',
                title: _k('settings.calendar_disconnect_google', 'Disconnect Google Calendar'),
                message: _k('settings.calendar_disconnect_confirm', 'Disconnect Google Calendar? Kazma stops reading and changing it until you connect it again here. Gmail stays connected.'),
                done: _k('settings.int.google_calendar_disconnected', 'Google Calendar disconnected'),
            });
        },

        /* The calendar card's own Microsoft sign-in: it keeps the tokens for
           Outlook Calendar only. The mail card's sign-in (connectMicrosoftOAuth)
           would also reconnect a mailbox the owner disconnected. */
        async connectOutlookCalendar() {
            if ((this.emailMs.client_id || '').trim()) {
                await this.saveMsClient();
            }
            await this._signIn('/api/calendar/oauth/microsoft/start', {},
                (error) => _k('settings.int.calendar_oauth_failed', 'Calendar OAuth failed: ') + error,
                _k('settings.int.could_not_start_microsoft_oauth', 'Could not start Microsoft OAuth'));
        },

        /* The same calendar-only sign-in with a code, for when Microsoft
           refuses the redirect (the Azure app has no web redirect URI). */
        async connectOutlookCalendarWithCode() {
            if (this.calendarMsPollTimer) {
                clearInterval(this.calendarMsPollTimer);
                this.calendarMsPollTimer = null;
            }
            this.calendarMsDevice = { user_code: '', verification_uri: '', device_code: '' };
            try {
                const resp = await fetch('/api/calendar/oauth/microsoft/device/start', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'X-Requested-With': 'XMLHttpRequest' },
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok || !data.device_code) {
                    throw new Error(data.error || ('HTTP ' + resp.status));
                }
                this.calendarMsDevice = {
                    user_code: data.user_code || '',
                    verification_uri: data.verification_uri_complete || data.verification_uri || 'https://microsoft.com/devicelogin',
                    device_code: data.device_code,
                };
            } catch (e) {
                showToast(_k('settings.int.calendar_oauth_failed', 'Calendar OAuth failed: ') + e.message, 'error');
                return;
            }
            this.calendarMsPolling = true;
            const device_code = this.calendarMsDevice.device_code;
            this.calendarMsPollTimer = setInterval(async () => {
                let data = {};
                try {
                    const resp = await fetch('/api/email/oauth/microsoft/device/poll', {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                        body: JSON.stringify({ device_code }),
                    });
                    data = await resp.json().catch(() => ({}));
                } catch (e) {
                    return;  // network hiccup: keep polling
                }
                if (data.ok && data.status === 'authorized') {
                    this._stopCalendarMsPoll();
                    showToast(_k('settings.int.outlook_calendar_connected', 'Outlook Calendar connected')
                        + (data.email ? _k('settings.int.as_account', ' as {email}', { email: data.email }) : ''), 'success');
                    await this.loadEmailStatus();
                } else if (data.status === 'failed' || data.status === 'expired') {
                    this._stopCalendarMsPoll();
                    showToast(data.error || _k('settings.int.authorization_failed', 'Authorization failed'), 'error');
                }
                // authorization_pending / slow_down: keep polling
            }, 5000);
        },

        _stopCalendarMsPoll() {
            if (this.calendarMsPollTimer) clearInterval(this.calendarMsPollTimer);
            this.calendarMsPollTimer = null;
            this.calendarMsPolling = false;
            this.calendarMsDevice = { user_code: '', verification_uri: '', device_code: '' };
        },

        async disconnectOutlookCalendar() {
            await this._disconnectCalendar({
                url: '/api/calendar/oauth/microsoft/disconnect',
                title: _k('settings.calendar_disconnect_outlook', 'Disconnect Outlook Calendar'),
                message: _k('settings.calendar_disconnect_outlook_confirm', 'Disconnect Outlook Calendar? Kazma stops reading and changing it until you connect it again here. Microsoft mail stays connected.'),
                done: _k('settings.int.outlook_calendar_disconnected', 'Outlook Calendar disconnected'),
            });
        },

        async _disconnectCalendar(opts) {
            if (!(await window.kazmaConfirm({
                title: opts.title,
                message: opts.message,
                confirmText: _k('settings.email_disconnect', 'Disconnect'),
                danger: true,
            }))) return;
            this.emailSaving = true;
            try {
                const resp = await fetch(opts.url, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'X-Requested-With': 'XMLHttpRequest' },
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || data.ok === false) throw new Error(data.error || _k('settings.int.failed', 'Failed'));
                showToast(opts.done, 'success');
            } catch (e) {
                showToast(_k('settings.int.disconnect_failed', 'Disconnect failed: ') + e.message, 'error');
            } finally {
                this.emailSaving = false;
            }
            await this.loadEmailStatus();
        },

        async disconnectGmail() {
            if (!(await window.kazmaConfirm({
                title: window.t ? t('settings.email_disconnect') : 'Disconnect',
                message: _k('settings.email_disconnect_gmail_confirm', 'Disconnect Gmail? Kazma stops reading and sending its mail. Google Calendar has its own switch on the calendar card below.'),
                confirmText: window.t ? t('settings.email_disconnect') : 'Disconnect',
                danger: true,
            }))) return;
            this.emailSaving = true;
            try {
                const resp = await fetch('/api/email/gmail/disconnect', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'X-Requested-With': 'XMLHttpRequest' },
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || data.ok === false) throw new Error(data.error || _k('settings.int.failed', 'Failed'));
                this.emailGmail = { address: '', app_password: '' };
                showToast(data.message || _k('settings.int.gmail_disconnected', 'Gmail disconnected'), 'success');
                await this.loadEmailStatus();
            } catch (e) {
                showToast(_k('settings.int.disconnect_failed', 'Disconnect failed: ') + e.message, 'error');
            } finally {
                this.emailSaving = false;
            }
        },

        async saveMsClient() {
            const client_id = (this.emailMs.client_id || '').trim();
            const client_secret = (this.emailMs.client_secret || '').trim();
            const tenant_id = (this.emailMs.tenant_id || 'common').trim() || 'common';
            if (!client_id) {
                showToast(window.t ? t('settings.email_ms_client_required') : 'Azure client ID required', 'error');
                return;
            }
            this.emailSaving = true;
            try {
                const resp = await fetch('/api/email/oauth/microsoft/client', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify({ client_id, client_secret, tenant_id }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
                showToast(data.message || _k('settings.int.microsoft_app_saved', 'Microsoft app saved'), 'success');
                await this.loadEmailStatus();
            } catch (e) {
                showToast(_k('settings.int.save_failed', 'Save failed: ') + e.message, 'error');
            } finally {
                this.emailSaving = false;
            }
        },

        async connectMicrosoft() {
            // Ensure client id is set first if user typed it
            if ((this.emailMs.client_id || '').trim()) {
                await this.saveMsClient();
            }
            this.emailMsConnecting = true;
            this.emailMsDevice = { user_code: '', verification_uri: '', device_code: '', message: '' };
            try {
                const resp = await fetch('/api/email/oauth/microsoft/device/start', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'X-Requested-With': 'XMLHttpRequest' },
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok) {
                    throw new Error(data.error || ('HTTP ' + resp.status));
                }
                this.emailMsDevice = {
                    user_code: data.user_code || '',
                    verification_uri: data.verification_uri_complete || data.verification_uri || 'https://microsoft.com/devicelogin',
                    device_code: data.device_code || '',
                    message: data.message || '',
                };
                showToast(window.t ? t('settings.email_ms_enter_code') : 'Enter the code at Microsoft', 'info');
                this._startMsPoll();
            } catch (e) {
                this.emailMsConnecting = false;
                showToast(_k('settings.int.microsoft_connect_failed', 'Microsoft connect failed: ') + e.message, 'error');
            }
        },

        _startMsPoll() {
            if (this.emailMsPollTimer) {
                clearInterval(this.emailMsPollTimer);
                this.emailMsPollTimer = null;
            }
            const device_code = this.emailMsDevice.device_code;
            if (!device_code) {
                this.emailMsConnecting = false;
                return;
            }
            const intervalMs = 5000;
            this.emailMsPollTimer = setInterval(async () => {
                try {
                    const resp = await fetch('/api/email/oauth/microsoft/device/poll', {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                        body: JSON.stringify({ device_code }),
                    });
                    const data = await resp.json().catch(() => ({}));
                    if (data.ok && data.status === 'authorized') {
                        clearInterval(this.emailMsPollTimer);
                        this.emailMsPollTimer = null;
                        this.emailMsConnecting = false;
                        this.emailMsDevice = { user_code: '', verification_uri: '', device_code: '', message: '' };
                        showToast(data.message || _k('settings.int.microsoft_connected', 'Microsoft connected'), 'success');
                        await this.loadEmailStatus();
                        return;
                    }
                    if (data.status === 'failed' || data.status === 'expired') {
                        clearInterval(this.emailMsPollTimer);
                        this.emailMsPollTimer = null;
                        this.emailMsConnecting = false;
                        showToast(data.error || _k('settings.int.authorization_failed', 'Authorization failed'), 'error');
                    }
                    // authorization_pending / slow_down → keep polling
                } catch (e) {
                    /* keep polling */
                }
            }, intervalMs);
        },

        async disconnectMicrosoft() {
            if (!(await window.kazmaConfirm({
                title: window.t ? t('settings.email_disconnect') : 'Disconnect',
                message: _k('settings.email_disconnect_ms_confirm', 'Disconnect Microsoft mail? Kazma stops reading and sending its mail. Outlook Calendar has its own switch on the calendar card below.'),
                confirmText: window.t ? t('settings.email_disconnect') : 'Disconnect',
                danger: true,
            }))) return;
            if (this.emailMsPollTimer) {
                clearInterval(this.emailMsPollTimer);
                this.emailMsPollTimer = null;
            }
            this.emailMsConnecting = false;
            this.emailSaving = true;
            try {
                const resp = await fetch('/api/email/oauth/microsoft/disconnect', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'X-Requested-With': 'XMLHttpRequest' },
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || data.ok === false) throw new Error(data.error || _k('settings.int.failed', 'Failed'));
                this.emailMsDevice = { user_code: '', verification_uri: '', device_code: '', message: '' };
                showToast(data.message || _k('settings.int.microsoft_disconnected', 'Microsoft disconnected'), 'success');
                await this.loadEmailStatus();
            } catch (e) {
                showToast(_k('settings.int.disconnect_failed', 'Disconnect failed: ') + e.message, 'error');
            } finally {
                this.emailSaving = false;
            }
        },

        xPositionGroup(name) {
            const button = document.getElementById('xr-open-' + name);
            const panel = document.getElementById('xr-panel');
            if (!button || !panel || button.nextElementSibling === panel) return;
            // Keep tab order identical to the visible order without recreating the editor.
            root.Alpine.mutateDom(() => button.after(panel));
        },

        xToggleGroup(name, button) {
            const top = button.getBoundingClientRect().top;
            this.xSelectSection(name === this.xSection ? '' : name);
            this.$nextTick(() => {
                let scroller = button.parentElement;
                while (scroller && !['auto','scroll'].includes(getComputedStyle(scroller).overflowY))
                    scroller = scroller.parentElement;
                scroller ||= document.scrollingElement;
                scroller.scrollTop += button.getBoundingClientRect().top - top;
                button.scrollIntoView({block:'nearest', behavior:'instant'});
            });
        },

        xSectionDirty(name) {
            if (name === 'account') return this.xAccountDirty();
            if (name === 'publishing') return this.xPublishingDirty;
            if (!this.xReplySavedSignature) return false;
            const before = JSON.parse(this.xReplySavedSignature), now = JSON.parse(this.xReplySettingsSnapshot());
            const groups = {subjects:['subjects','references','editorial'], voice:['ai'], job:['jobs','summoners']};
            const fields = {mode:['mode','enabled','stance_check'], voice:['reply_style','post_length'],
                subjects:['use_knowledge','knowledge_library'], limits:[...this.xLimitKeys(), 'fixed_rules'],
                job:['trigger','summoners','summoner_policy','allow_emoji_mood','unmatched','open_thread_marker','close_thread_marker']};
            return (groups[name] || []).some(k => JSON.stringify(before[k]) !== JSON.stringify(now[k])) ||
                (fields[name] || []).some(k => JSON.stringify(before.values[k]) !== JSON.stringify(now.values[k]));
        },

        xSubjectAutomatic(card) {
            const ready = this.xReply.readiness;
            // A used-up limit delays a reply; it doesn't hand the subject to a person.
            const spent = ['daily', 'posts', 'monthly', 'reads', 'models', 'tokens'];
            const byItself = ready?.automatic || (ready?.mode === 'auto' && ready.stops?.length > 0 &&
                ready.stops.every(row => spent.includes(row.key.split('.').pop())));
            return !!(byItself && card.allow_draft && (card.allow_auto || this.xReply.auto_owner_override)
                && !card._newCard && !ready.subjects?.some(row => row.subject === (card.target || card.id)));
        },

        xSectionSummary(name) {
            const count = (k,n) => root.kazmaCount('settings.xt.' + k, Number(n) || 0);
            const said = k => root.t('settings.xt.' + k);
            const r = this.xReply, s = this.xStatus;
            const state = ['account','publishing'].includes(name) ? this.xStatusLoaded : this.xReplyLoaded;
            if (!state) return root.t(this.xReplyLoading || this.xLoading ? 'common.loading' : 'settings.xt.status_error');
            switch (name) {
                case 'mode': return [said(r.mode), said(r.owner_override?.unrestricted ? 'unrestricted' :
                    r.owner_override?.active ? 'owner' : 'normal')].join(' · ');
                case 'limits': return [r.max_replies_per_day === 0 ? said('no_limit') : count('replies_day', r.max_replies_per_day),
                    count('posts_day', r.max_posts_per_day), count('posts_month', r.max_posts_per_month)].join(' · ');
                case 'subjects': return [count('subjects_count', r.subjects.length),
                    count('automatic_count', r.subjects.filter(card => this.xSubjectAutomatic(card)).length)].join(' · ');
                case 'voice': return [said('style_' + r.reply_style.language), said('style_' + r.reply_style.length)].join(' · ');
                case 'job': return [said('job_' + (this.xJobActive || 'legacy')),
                    said(r.summoner_policy === 'allowlist' ? 'listed' : 'everyone')].join(' · ');
                case 'publishing': {
                    const policy = s.governance;
                    if (!policy) return said('status_error');
                    const paused = ['pause_all','pause_auto','pause_schedule'].filter(k => policy[k]).map(k => root.t('x_studio.' + k));
                    if (policy.paused_subjects?.length) paused.push(root.t('x_studio.subject_pauses'));
                    if (policy.level === 'crisis') paused.push(root.t('x_studio.crisis'));
                    return paused.join(' · ') || said('none_paused');
                }
                case 'account': return [s.verified_username ? '@' + s.verified_username : s.handle,
                    root.t(s.configured ? 'settings.x_configured' : 'settings.x_not_configured')].filter(Boolean).join(' · ');
                default: return '';
            }
        },

        xDuration(value) {
            if (!Number.isInteger(value) || value < 0) return '—';
            const unit = name => root.t('settings.xt.duration_' + name);
            if (value === 3600) return unit('hour');
            if (value === 60) return unit('min');
            return [[Math.floor(value / 3600), 'h'], [Math.floor(value / 60) % 60, 'm'], [value % 60, 's']]
                .filter(([n, k]) => n || (!value && k === 's')).map(([n, k]) => n + ' ' + unit(k)).join(' ');
        },

        xReviewLevel() {
            return this.xReply.owner_override?.unrestricted ? 'unrestricted' : this.xOverrideOn() ? 'owner' : 'normal';
        },

        xReviewChoice(level) {
            if (level === this.xReviewLevel()) return;
            // The existing second confirmation is available only after the first.
            if (level === 'unrestricted' && !this.xReply.owner_override?.active) return;
            return this.xToggleOwnerOverride(level === 'unrestricted' ||
                (level === 'owner' && this.xReviewLevel() === 'unrestricted'));
        },

        xSetupStart(requested, incoming) {
            const url = new URL(root.location.href);
            const section = incoming || url.searchParams.get('section');
            this.xSubjectsOnly = section === 'subjects-only';
            const anchor = url.hash.slice(1);
            const known = ['mode','limits','subjects','voice','job','publishing','account'];
            const redirected = url.searchParams.has('x_oauth') ? 'account' : '';
            this.xSection = this.xSubjectsOnly ? 'subjects' : this.xDestination(anchor) ||
                (known.includes(section) ? section : redirected);
            this.xPublishingOpened = this.xSection === 'publishing';
            if (redirected) this.$nextTick(() => { const group = document.getElementById('xr-group-title'); if (group) group.open = true; });
            if (anchor) this.xFocus(anchor);
            if (this.xSetupSteps.includes(requested)) this.xSetupStep = requested;
        },

        xDestination(anchor) {
            if (!anchor) return '';
            if (/^xr-group-(keys|title)/.test(anchor)) return 'account';
            if (/^xr-group-(model|ai|quick|advanced|try)/.test(anchor)) return 'voice';
            if (/^xr-group-pace/.test(anchor)) return 'limits';
            if (/^xr-group-(references|transfer|policy)/.test(anchor)) return 'subjects';
            if (/^xr-group-(extra|threads)/.test(anchor)) return 'job';
            if (/^xs-(group|level|statement|daily|history|controls)/.test(anchor)) return 'publishing';
            if (/^(x-policy|xr-(id|match|mood|side|view|scope|tones|libraries|advanced|style-\d+|policy-import))/.test(anchor)) return 'subjects';
            if (/^(x-max|xr-(day|target$|thread$|floor|cooldown|poll|budget))/.test(anchor)) return 'limits';
            if (/^xr-(allow|subject|target-|refs|notes)/.test(anchor)) return 'subjects';
            if (/^(f-x-reply|xr-(style|ai|model|voice|length|role|preview|post))/.test(anchor)) return 'voice';
            if (/^xr-(job|active|policy|summoners|trigger|open|close)/.test(anchor)) return 'job';
            if (/^(x-account|x-api|xr-api|xr-connection)/.test(anchor)) return 'account';
            return 'mode';
        },

        xFocus(id) {
            const dest = this.xDestination(id);
            if (dest && !this.xSetupStep && !this.xSubjectsOnly) this.xSection = dest;
            const match = /^xr-[a-z-]+-(\d+)(?:-[a-z-]+)?$/.exec(id);
            if (match && this.xSection === 'subjects') {
                this.xReplyOpen = Number(match[1]);
                const card = this.xReply.subjects[this.xReplyOpen];
                if (card && !id.startsWith('xr-target-')) card._advanced = true;
            }
            this.$nextTick(() => {
                const el = document.getElementById(id);
                if (!el) return;
                for (let node = el.parentElement; node; node = node.parentElement)
                    if (node.tagName === 'DETAILS') node.open = true;
                el.scrollIntoView({block:'center'});
                el.focus({preventScroll:true});
            });
        },

        xSelectSection(name) {
            this.xSection = name;
            if (name === 'publishing') this.xPublishingOpened = true;
            const url = new URL(root.location.href);
            url.searchParams.set('tab','settings');
            if (name) url.searchParams.set('section',name);
            else url.searchParams.delete('section');
            url.searchParams.delete('setup');
            url.hash = '';
            if (root.kazmaReplacePanel) root.kazmaReplacePanel(url);
            else root.history.replaceState(root.history.state, '', url);

        },

        xSetupVisit(step) {
            if (step && !this.xSetupSteps.includes(step)) return;
            this.xSetupStep = step;
            if (!step) this.xSelectSection('mode');
            const url = new URL(root.location.href);
            url.searchParams.set('tab', 'settings');
            if (step) url.searchParams.set('setup', step);
            else url.searchParams.delete('setup');
            url.hash = '';
            root.history.replaceState(root.history.state, '', url);
            this.$nextTick(() => document.getElementById('xr-setup-heading')?.focus());
        },

        xSetupMove(delta) {
            const next = this.xSetupSteps[this.xSetupSteps.indexOf(this.xSetupStep) + delta];
            if (next) this.xSetupVisit(next);
        },

        xJobDefaults(job) {
            const jobs = {
                personal: ['short', 'natural', false], brand: ['standard', 'none', false],
                support: ['short', 'none', true], community: ['standard', 'natural', false],
                research: ['full', 'none', true], official: ['standard', 'none', true]
            };
            if (!Object.hasOwn(jobs, job)) return null;
            const [length, slang, needsLibrary] = jobs[job];
            return { length, slang, needsLibrary };
        },

        xJobSignature() {
            return JSON.stringify({active:this.xJobActive, limits:this.xJobLimits});
        },

        xReadJobs(saved, preserve) {
            const active = saved?.active || '';
            const limits = saved?.limits || {};
            this.xJobBaseline = JSON.stringify({active, limits});
            if (!preserve) {
                this.xJobActive = active;
                this.xSetupJob = active || 'custom';
                this.xJobLimits = {...limits};
            }
        },

        xJobChanged() {
            return !!this.xJobBaseline && this.xJobBaseline !== this.xJobSignature();
        },

        async xSetupUseJob(job) {
            if (!this.xReplyLoaded || this.xReplySaving || this.xReplyLoading) return;
            if (job === 'custom') {
                this.xSetupJob = job;
                if (this.xJobLimits?.[job]) this.xJobActive = job;
                this.xSetupVisit('connection');
                return;
            }
            const preset = this.xJobDefaults(job);
            if (!preset) return;
            const before = this.xReplySettingsSnapshot();
            const message = [root.t('settings.xt.preset_effect'), root.t('settings.xt.style_source'),
                root.t('settings.xt.style_' + preset.length), root.t('settings.xt.style_' + preset.slang)];
            if (preset.needsLibrary) message.push(root.t('settings.xt.preset_sources'));
            if (!await root.kazmaConfirm({ title: root.t('settings.xt.job_' + job),
                message: message.join('\n'), confirmText: root.t('settings.xt.apply_form') })) return;
            if (this.xReplySaving || this.xReplyLoading || this.xReplySettingsSnapshot() !== before) {
                showToast(root.t('settings.xt.preview_changed'), 'warning');
                return;
            }
            this.xSetupJob = job;
            if (this.xJobLimits?.[job]) this.xJobActive = job;
            Object.assign(this.xReply, { enabled: false, mode: 'draft', stance_check: true,
                reply_style: { language: 'source', dialect: '', length: preset.length, slang: preset.slang,
                    allow_uncensored_language: false, profanity: 'none' } });
            this.xReplyPreview.result = null;
            this.xReplyModelResult = null;
            this.xSetupVisit('connection');
        },

        xVoiceProposal(voice, request) {
            const dialects = { msa: 'الفصحى', kw: 'الكويتية', sa: 'السعودية', ae: 'الإماراتية', gulf: 'الخليجية', eg: 'المصرية' };
            const phrases = new Map([
                ['reply in kuwaiti arabic', 'kw'], ['رد بالكويتي', 'kw'],
                ['reply in saudi arabic', 'sa'], ['رد بالسعودي', 'sa'],
                ['reply in emirati arabic', 'ae'], ['رد بالإماراتي', 'ae'],
                ['reply in gulf arabic', 'gulf'], ['رد بالخليجي', 'gulf'],
                ['reply in egyptian arabic', 'eg'], ['رد بالمصري', 'eg'],
                ['reply in formal arabic', 'msa'], ['رد بالفصحى', 'msa'],
                ['reply in english', 'en'], ['رد بالإنجليزية', 'en'],
                ['reply in arabic and english', 'bilingual'], ['رد بالعربية والإنجليزية', 'bilingual'],
                ['match the original language', 'source'], ['رد بلغة المنشور', 'source'],
                ['keep it short', 'short'], ['اختصر', 'short'],
                ['keep it formal', 'formal'], ['خلك رسمي', 'formal']
            ]);
            if (!voice && (typeof request !== 'string' || request.length > 300)) return null;
            const variants = {
                en:['english','use english','بالإنجليزي','بالانجليزي','بالانجليزية','بالإنجليزية'],
                msa:['formal arabic','modern standard arabic','الفصحى','بالعربية الفصحى','بالفصحى'],
                kw:['kuwaiti','kuwaiti arabic','باللهجة الكويتية','بالكويتي'],
                sa:['saudi','saudi arabic','باللهجة السعودية','بالسعودي'],
                ae:['emirati','emirati arabic','باللهجة الإماراتية','بالإماراتي','بالاماراتي'],
                gulf:['gulf arabic','باللهجة الخليجية','بالخليجي'],
                eg:['egyptian arabic','باللهجة المصرية','بالمصري'],
                bilingual:['bilingual','in both languages','باللغتين','بالعربي والإنجليزي','بالعربي والانجليزي',
                    'بالعربية والإنجليزية','بالعربية والانجليزية','arabic and english','english and arabic'],
                source:['match the post language','same language','بنفس لغة المنشور','بلغة المنشور'],
                short:['one sentence','in one sentence','keep it brief','make it short','بجملة واحدة','جملة واحدة','خله قصير','خلي الرد قصير'],
                standard:['up to two sentences','two sentences','في جملتين','بجملتين','جملتين'],
                full:['as long as needed','full length','بالتفصيل','حسب الحاجة'],
                formal:['no slang','formal tone','without slang','بدون عامية','بأسلوب رسمي','رسمي'],
                natural:['conversational tone','keep it conversational','sound natural','بأسلوب طبيعي','خله طبيعي','خلك عفوي']
            };
            for (const [key, options] of Object.entries(variants)) {
                for (const option of options) phrases.set(option, key);
            }
            const match = clause => phrases.get(clause) || phrases.get(clause.replace(
                /^(?:reply in |answer in |write in |respond in |رد |اكتب |جاوب |أجب )/u, ''));
            const parts = [];
            if (voice) parts.push(voice);
            else {
                // Resolve language pairs before separating adjacent instructions.
                const text = request.normalize('NFKC').toLowerCase().replace(/[ـ\u064B-\u0652]/gu, '')
                    .replace(/[ \t]+/gu, ' ').trim().replace(/^(?:please |لو سمحت |من فضلك )/u, '');
                for (let clause of text.split(/[,،\n;؛]/u)) {
                    clause = clause.trim().replace(/\.$/u, '');
                    if (match(clause)) parts.push(match(clause));
                    else {
                        clause = clause.replace(/(?:arabic and english|english and arabic)/gu, 'bilingual');
                        clause = clause.replace(/بالعربي(?:ة)? وال[إا]نجليزي(?:ة)?/gu, 'باللغتين');
                        parts.push(...clause.split(/ and | و ?/u).map(match));
                    }
                }
            }
            const changes = {};
            for (const part of parts) {
                if (['short','standard','full'].includes(part)) {
                    if (changes.length) return null;
                    changes.length = part;
                } else if (part === 'formal' || part === 'natural') {
                    if (changes.slang) return null;
                    changes.slang = part === 'formal' ? 'none' : 'natural';
                } else if (changes.language || !part) return null;
                else if (Object.hasOwn(dialects, part)) {
                    Object.assign(changes, { language: 'ar', dialect: dialects[part] });
                } else if (['en', 'source', 'bilingual'].includes(part)) {
                    Object.assign(changes, { language: part, dialect: '' });
                } else return null;
            }
            return changes;
        },

        async xVoiceReview(voice) {
            const request = this.xVoiceRequest;
            const changes = this.xVoiceProposal(voice, request);
            if (!changes) { showToast(root.t('settings.xt.voice_unknown'), 'warning'); return; }
            const before = this.xReplySettingsSnapshot();
            const styleWord = (field, value) => field === 'dialect' ? value || '—' : root.t('settings.xt.style_' + value);
            const diff = Object.entries(changes).map(([field, value]) => root.t('settings.xt.style_' + field)
                + ' · ' + styleWord(field, this.xReply.reply_style[field]) + ' → ' + styleWord(field, value));
            if (!await root.kazmaConfirm({ title: root.t('settings.xt.voice_review'),
                message: [root.t('settings.xt.voice_review_hint'), ...diff].join('\n'),
                confirmText: root.t('settings.xt.apply_form') })) return;
            if (before !== this.xReplySettingsSnapshot() || request !== this.xVoiceRequest || this.xReplySaving || this.xReplyLoading) {
                showToast(root.t('settings.xt.preview_changed'), 'warning');
                return;
            }
            Object.assign(this.xReply.reply_style, changes);
            this.xReplyPreview.result = null;
            this.xReplyModelResult = null;
        },

        xSetupIdentity(account) {
            if (!account) {
                this.xSetupClock = this.xSetupSeconds = null;
            } else if (this.xSetupClock?.account !== account) {
                this.xSetupClock = { account, started: performance.now() };
                this.xSetupSeconds = null;
            }
        },

        // Every answer that holds the status: a read, a save, the test, a disconnect.
        _xStatusTake(data) {
            Object.assign(this.xStatus, data);
            this.xStatusLoaded = true;
            this.listFailed.xStatus = false;
        },

        xAccountDirty() {
            const f = this.xForm, a = this.xApiForm;
            return !!(f && (f.api_key || f.api_key_secret || f.access_token || f.access_token_secret ||
                (this.xStatusLoaded && (f.handle !== (this.xStatus.handle || '') || f.enabled !== !!this.xStatus.enabled)))) ||
                !!(a && (a.client_secret || a.bearer_token || a.client_id !== (this.xApi.client_id || '')));
        },

        async loadXStatus() {
            if (this.xAccountDirty() && !await this._xLeave()) return;
            this.xLoading = true;
            let loaded = false;
            try {
                const data = await this._fetch('/api/x/status');
                loaded = !!(data && !data.error);
                if (loaded) {
                    this._xStatusTake(data);
                    this.xSetupIdentity(data.verified_account_id);
                    this.xForm.handle = data.handle || '';
                    for (const key of ['api_key','api_key_secret','access_token','access_token_secret']) this.xForm[key] = '';
                    this.xForm.enabled = !!data.enabled;
                }
            } catch (e) {
                showToast(_k('settings.int.failed_to_load_x_status', 'Failed to load X status: ') + e.message, 'error');
            } finally {
                this.xLoading = false;
                if (!loaded) {
                    this.xStatusLoaded = false;
                    this.listFailed.xStatus = true;
                }
            }
            await this.loadXApiAccess();
        },

        // ── The whole X API: Bearer token and Sign in with X ─────────
        _xApiTake(data, sent = null) {
            Object.assign(this.xApi, data, { loaded: true });
            const form = this.xApiForm;
            if (!sent || sent.remove_client || ('client_id' in sent && sent.client_id === form.client_id))
                form.client_id = data.client_id || '';
            for (const key of ['client_secret', 'bearer_token']) {
                if (!sent || (key in sent && sent[key] === form[key])) form[key] = '';
            }
        },

        /* The sign-in's answer comes back on the address (?x_oauth=ok|error):
           a full page load from X's redirect, worded here in the page's
           language, then taken off the address. */
        _xSignInResult() {
            let url;
            try { url = new URL(window.location.href); } catch (e) { return; }
            const result = url.searchParams.get('x_oauth');
            if (!result) return;
            if (result === 'ok') {
                const who = url.searchParams.get('username');
                showToast(_k('settings.xapi.signed_in', 'Signed in with X{who}.', { who: who ? ' (@' + who + ')' : '' }), 'success');
            } else {
                const code = url.searchParams.get('msg') || '';
                const why = window.kazmaSignInFailed(url.searchParams.get('reason'),
                    _k('settings.xapi.err.' + code, code || _k('settings.xapi.err.refused', 'X refused the sign-in')));
                showToast(_k('settings.xapi.sign_in_failed', 'Sign in with X failed: {error}', { error: why }), 'error');
            }
            ['x_oauth', 'username', 'msg', 'reason'].forEach(function (k) { url.searchParams.delete(k); });
            history.replaceState(null, '', url.pathname + url.search + url.hash);
        },

        async loadXApiAccess() {
            this._xSignInResult();
            const data = await window.kazmaGetJson('/api/x/api-access');
            const loaded = !!(data && data.ok);
            if (loaded) this._xApiTake(data);
            this.listFailed.xApi = !loaded;
        },

        async saveXApiAccess(body) {
            this.xApiSaving = true;
            try {
                const resp = await fetch('/api/x/api-access', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    credentials: 'same-origin',
                    body: JSON.stringify(body || {}),
                });
                const data = await resp.json().catch(function () { return {}; });
                if (!resp.ok || data.ok === false) {
                    showToast(_k('settings.xapi.save_failed', 'Could not save: {error}', { error: window.kazmaErrorText(data, 'HTTP ' + resp.status) }), 'error');
                    return;
                }
                this._xApiTake(data, body);
                showToast(_k('settings.xapi.saved', 'Saved.'), 'success');
            } catch (e) {
                showToast(_k('settings.xapi.save_failed', 'Could not save: {error}', { error: e.message }), 'error');
            } finally {
                this.xApiSaving = false;
            }
        },

        async signInWithX() {
            this.xApiSaving = true;
            try {
                const data = await window.kazmaStartSignIn('/api/x/oauth2/start', { every_scope: !!this.xApiEveryScope });
                if (data.ok) return;  // on the way to X
                const code = data.code || '';
                const why = window.kazmaSignInProblem(data, _k('settings.xapi.err.' + code, data.error || ('HTTP ' + data.status)));
                showToast(_k('settings.xapi.sign_in_failed', 'Sign in with X failed: {error}', { error: why }), 'error');
            } catch (e) {
                showToast(_k('settings.xapi.sign_in_failed', 'Sign in with X failed: {error}', { error: e.message }), 'error');
            }
            this.xApiSaving = false;
        },

        async signOutOfX() {
            this.xApiSaving = true;
            try {
                const resp = await fetch('/api/x/oauth2/sign-out', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    credentials: 'same-origin',
                });
                const data = await resp.json().catch(function () { return {}; });
                if (!resp.ok || data.ok === false) {
                    showToast(_k('settings.xapi.save_failed', 'Could not save: {error}', { error: data.error || ('HTTP ' + resp.status) }), 'error');
                    return;
                }
                this._xApiTake(data);
                showToast(_k('settings.xapi.signed_out', 'Signed out of X (OAuth 2.0).'), 'success');
            } catch (e) {
                showToast(_k('settings.xapi.save_failed', 'Could not save: {error}', { error: e.message }), 'error');
            } finally {
                this.xApiSaving = false;
            }
        },

        async removeXClient() {
            if (!(await window.kazmaConfirm({
                title: _k('settings.xapi.remove_client', 'Remove the OAuth 2.0 client'),
                message: _k('settings.xapi.remove_client_confirm', 'Remove the client ID and secret, and sign out of X (OAuth 2.0)?'),
                confirmText: _k('settings.xapi.remove', 'Remove'),
                danger: true,
            }))) return;
            await this.saveXApiAccess({ remove_client: true });
        },

        async saveXCredentials() {
            this.xSaving = true;
            try {
                const resp = await fetch('/api/x/credentials', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    credentials: 'same-origin',
                    body: JSON.stringify({
                        api_key: this.xForm.api_key,
                        api_key_secret: this.xForm.api_key_secret,
                        access_token: this.xForm.access_token,
                        access_token_secret: this.xForm.access_token_secret,
                        handle: this.xForm.handle,
                        enabled: this.xForm.enabled,
                    }),
                });
                const data = await resp.json().catch(function () { return {}; });
                if (!resp.ok || !data.ok || !data.saved || data.enabled !== this.xForm.enabled) {
                    showToast(window.kazmaErrorText(data, _k('settings.int.save_failed_2', 'Save failed')), 'error');
                    return;
                }
                this.xForm.api_key = '';
                this.xForm.api_key_secret = '';
                this.xForm.access_token = '';
                this.xForm.access_token_secret = '';
                this._xStatusTake(data);
                this.xSetupIdentity(data.verified_account_id);
                showToast(_k('settings.int.x_credentials_saved_vaulted_test', 'X credentials saved (vaulted). Test the connection next.'), 'success');
            } catch (e) {
                showToast(_k('settings.int.save_failed', 'Save failed: ') + e.message, 'error');
            } finally {
                this.xSaving = false;
            }
        },

        async testXConnection() {
            this.xSaving = true;
            try {
                const resp = await fetch('/api/x/test', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    credentials: 'same-origin',
                });
                const data = await resp.json().catch(function () { return {}; });
                if (!resp.ok || data.ok === false) {
                    showToast(window.kazmaErrorText(data, _k('settings.int.x_test_failed', 'X test failed')), 'error');
                    return;
                }
                this._xStatusTake(data);
                this.xSetupIdentity(data.verified_account_id);
                var who = data.verified_username ? (' @' + data.verified_username) : '';
                showToast(_k('settings.int.x_api_ok', 'X account verified{who}. Confirm Write permission in the X developer console.', { who: who }), 'success');
                if (this.xReplyLoaded && !this.xEditorialAccount && data.verified_account_id) {
                    await this.xLoadAccountReviews(data.verified_account_id);
                }
            } catch (e) {
                showToast(_k('settings.int.x_test_failed_2', 'X test failed: ') + e.message, 'error');
            } finally {
                this.xSaving = false;
            }
        },

        async disconnectX() {
            if (!(await window.kazmaConfirm({
                title: _k('settings.int.disconnect_x', 'Disconnect X'),
                message: _k('settings.int.remove_the_four_oauth_keys', 'Remove the four OAuth keys from the vault and disable posting?'),
                confirmText: _k('settings.int.disconnect', 'Disconnect'),
                danger: true,
            }))) return;
            this.xSaving = true;
            try {
                const resp = await fetch('/api/x/disconnect', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    credentials: 'same-origin',
                });
                const data = await resp.json().catch(function () { return {}; });
                if (!resp.ok || data.ok === false) {
                    showToast(window.kazmaErrorText(data, _k('settings.int.disconnect_failed_2', 'Disconnect failed')), 'error');
                    return;
                }
                this._xStatusTake(data);
                this.xSetupIdentity(null);
                this.xForm.enabled = false;
                showToast(_k('settings.int.x_connector_disconnected', 'X connector disconnected.'), 'success');
            } catch (e) {
                showToast(_k('settings.int.disconnect_failed', 'Disconnect failed: ') + e.message, 'error');
            } finally {
                this.xSaving = false;
            }
        },

        // ── X auto-reply ─────────────────────────────────────────────

        async xLoadAccountReviews(account) {
            try {
                const data = await this._fetch('/api/x/reply');
                if (this.xReplySaving || this.xReplyLoading || this.xEditorialAccount ||
                    account !== this.xStatus.verified_account_id || account !== data.jobs?.account ||
                    account !== data.editorial?.account || data.settings_revision !== this.xReply.settings_revision) {
                    throw Error();
                }
                const chosen = this.xJobActive;
                this.xReadJobs(data.jobs);
                if (chosen) this.xSetupJob = this.xJobActive = chosen;
                this.xReadEditorial(data.editorial);
                const baseline = JSON.parse(this.xReplySavedSignature);
                baseline.editorial = this.xEditorial;
                baseline.jobs = this.xJobBaseline;
                this.xReplySavedSignature = JSON.stringify(baseline);
            } catch {
                showToast(root.t('x_studio.editorial_reload'), 'warning');
            }
        },

        xReadEditorial(register, preserve) {
            const notes = (register?.notes || []).map(({id,kind,title,text,day,through}) =>
                ({id,kind,title,text,day,through}));
            if (!preserve) {
                this.xEditorialAccount = register?.account || '';
                this.xEditorial = notes;
            }
            this.xEditorialBaseline = JSON.stringify(notes);
        },

        xEditorialReady() {
            return !!this.xEditorialAccount && this.xEditorialAccount === this.xStatus?.verified_account_id &&
                Number.isSafeInteger(this.xReply.settings_revision);
        },

        xAddEditorial() {
            if (!this.xEditorialReady() || this.xEditorial.length >= 20 || this.xReplySaving) return;
            const day = new Date().toISOString().slice(0, 10);
            const through = new Date(Date.now() + 29 * 86400000).toISOString().slice(0, 10);
            this.xEditorial.push({id:root.kazmaRandomId(),kind:'fact',title:'',text:'',day,through});
        },

        async loadXReply(undo = false) {
            if (!undo && this.xReplyHasChanges() && !await this._xLeave()) return;
            this.xReplyLoading = true;
            try {
                const data = await this._fetch('/api/x/reply');
                if (data && data.ok !== false) {
                    Object.assign(this.xReply, {_fixedReset:false, _fixedError:null, _wordLines:null, _siteLines:null}, data);
                    this.xReplyRoleBindings = {};
                    (data.ai_roles || []).forEach(role => {
                        this.xReplyRoleBindings[role] = Object.assign({ selection: 'inherit', provider: '', model: '' }, ((data.ai || {}).roles || {})[role] || {});
                    });
                    this.xReplySummonersText = (data.summoners || []).join(', ');
                    this.xReplyReferencesText = (data.drafting_references || []).join('\n');
                    this.xReadEditorial(data.editorial);
                    this.xReadJobs(data.jobs);
                    this.xReplyProblems = [];
                    this.xReplyPolicyBaseline = JSON.parse(JSON.stringify(data.subjects || []));
                    this.xReplyPolicyStaged = false;
                    this.xReplySavedSignature = this.xReplySettingsSnapshot();
                    this.xReplyLoaded = true;
                    const anchor = root.location?.hash?.slice(1);
                    if (anchor && this.xSection) this.xFocus(anchor);
                }
            } catch (e) {
                showToast(_k('settings.int.failed_to_load_auto_reply', 'Failed to load auto-reply settings: ') + e.message, 'error');
            } finally {
                this.xReplyLoading = false;
            }
            this.loadXReplyLibraries();
        },

        // Why automatic publishing is held, in the page's language. The
        // server sends a code (auto_qualification_hold_code); its English
        // sentence is what drafts and logs record.
        xReplyHoldText() {
            switch (this.xReply.auto_qualification_hold_code) {
                case 'job_draft':
                    return _k('settings.xt.hold.job_draft', 'This job allows drafts only. Review the active job for this account.');
                case 'stance_check_off':
                    return _k('settings.xt.hold.stance_check_off', 'Unattended posting requires mandatory verification. Enable stance checking and complete release evaluation.');
                case 'evaluation_missing':
                    return _k('settings.xt.hold.evaluation_missing', 'Unattended posting needs a current human-reviewed bilingual evaluation. Draft held for approval.');
                case 'evaluation_stale':
                    return _k('settings.xt.hold.evaluation_stale', 'The X release evaluation is invalid or stale. Draft held for revalidation and approval.');
                case 'evaluation_unverifiable':
                    return _k('settings.xt.hold.evaluation_unverifiable', 'Release qualification could not be verified. Draft held for approval.');
                case 'permission_missing':
                    return _k('settings.xt.hold.permission_missing', 'Confirm in Publishing controls that this account follows X’s automation rules.');
                case 'publishing_paused':
                    return _k('settings.xt.hold.publishing_paused', 'Publishing controls are holding automatic replies.');
                case 'informative_miss_unproven':
                    return _k('settings.xt.hold.informative_miss_unproven', 'Informative auto needs a shadow case whose reply is the fixed miss line. Draft held for approval.');
                default:
                    return '';
            }
        },

        // Why "auto — post without asking" cannot be chosen now: a code the
        // page words beside the control (settings.xt.auto_block.<code>), ""
        // when it can. The rule is a safety rule and stays as it is: auto
        // only outside the guided setup, once a job change is saved, for a
        // chosen job, and when that job's limit is not drafts only.
        xAutoBlock() {
            if (this.xSetupStep) return 'setup';
            if (this.xJobChanged()) return 'job_changed';
            if (!this.xJobActive && this.xReply.jobs?.rebind) return 'choose_job';
            // The owner's override clears a job's drafts-only limit.
            if (this.xJobLimits?.[this.xJobActive] === 'draft' && !this.xReply.owner_override?.active) return 'job_draft';
            return '';
        },

        xAutoBlockText() {
            switch (this.xAutoBlock()) {
                case 'setup':
                    return _k('settings.xt.auto_block.setup', 'Auto is not offered during the guided setup. Finish the steps or open All settings, then choose auto.');
                case 'job_changed':
                    return _k('settings.xt.auto_block.job_changed', 'Auto is unavailable until the job change is saved. Save it in draft or off mode first.');
                case 'choose_job':
                    return _k('settings.xt.auto_block.choose_job', 'Auto needs a chosen job for this account. Choose the active reply job in Job and audience and save it.');
                case 'job_draft':
                    return _k('settings.xt.auto_block.job_draft', 'The active job allows drafts only. To allow auto, set its limit to “Allow qualified automatic replies”, save in draft mode, then pass the qualification.');
                default:
                    return '';
            }
        },

        // The mode the server holds (what the page loaded or last saved),
        // not the one being edited.
        xReplySavedMode() {
            try { return JSON.parse(this.xReplySavedSignature).values.mode || ''; } catch { return ''; }
        },

        // Saved as auto while automatic publishing is held: the server
        // drafts every reply and waits for approval (reply.py auto_hold), so
        // the page says that, not "auto" (§59).
        xReplyAutoHeld() {
            return this.xReplySavedMode() === 'auto' && !!this.xReply.auto_qualification_hold_code;
        },

        // The holds a human-reviewed evaluation clears (X Agent's
        // qualification, POST /api/x/reply/qualification).
        xReplyHoldNeedsQualification() {
            return ['evaluation_missing', 'evaluation_stale', 'evaluation_unverifiable', 'informative_miss_unproven']
                .includes(this.xReply.auto_qualification_hold_code);
        },

        // The owner's override of Kazma's own limits (x_api.owner_override,
        // 2026-12-19): the switch shows what the server holds, never what
        // was clicked; turning it on asks first in Kazma's own dialog.
        xOverrideOn() {
            return !!(this.xReply.owner_override && this.xReply.owner_override.enabled);
        },

        // Saved as auto and released by the override: where the hold would
        // show, the page says it is on.
        xReplyAutoOverride() {
            return this.xReplySavedMode() === 'auto' && !!this.xReply.auto_owner_override && this.xReply.readiness?.automatic !== false;
        },

        // Stored on, but not holding now: why, in the page's language.
        xOverrideVoidText() {
            const o = this.xReply.owner_override || {};
            if (!o.enabled || o.active) return '';
            switch (o.reason) {
                case 'account_changed':
                    return _k('settings.xt.override.void.account_changed', 'Off: the connected X account changed since you turned it on. Turn it on again for this account.');
                case 'account_unverified':
                    return _k('settings.xt.override.void.account_unverified', 'Off until the connected X account is tested again in Settings.');
                case 'acknowledgement_changed':
                    return _k('settings.xt.override.void.acknowledgement_changed', 'Off: the warning changed since you accepted it. Read it and turn it on again.');
                case 'restored':
                    return _k('settings.xt.override.void.restored', 'Off: Kazma was restored since you turned it on. Turn it on again if you still want it.');
                default:
                    return _k('settings.xt.override.void.invalid', 'Off: the saved override could not be read. Turn it on again if you still want it.');
            }
        },

        async xToggleOwnerOverride(secondLevel = false) {
            if (this.xOverrideBusy || !this.xReply.can_edit_subjects) return;
            const enable = secondLevel || !this.xOverrideOn();
            const unrestricted = secondLevel && !this.xReply.owner_override.unrestricted;
            const filters = this.xReply.saved_filters || {};
            const revision = this.xReply.settings_revision;
            const restrictions = [];
            if (unrestricted && filters.allowlist) restrictions.push(root.t('settings.xt.hold.allowlist'));
            if (unrestricted && filters.trigger) restrictions.push(root.t('settings.xt.hold.trigger') + ' “' + filters.trigger + '”');
            let clearFilters = false;
            if (unrestricted || (enable && !secondLevel)) {
                const message = unrestricted ? [
                    _k('settings.xt.unrestricted_review', 'Review automatic replies'),
                    _k('settings.xt.unrestricted_limits', 'Review limits'),
                    ...restrictions,
                ].join('\n\n') : [
                    _k('settings.xt.override.confirm_review', 'This account will answer anyone who speaks to it, on every subject, political ones too, with no approval from you.'),
                    _k('settings.xt.override.confirm_rules', 'You confirm what X requires: the Automated label is on, and the bio says who runs the account and how people stop its replies.'),
                    _k('settings.xt.override.confirm_checks', 'Still in force: one reply per mention, STOP requests, the safety check, your pauses and the daily caps. A reply that contradicts its sources is not sent, and one with no answer in your libraries waits for you.'),
                    _k('settings.xt.override.confirm_bait', 'Anyone who can summon the account can try to bait it.'),
                    _k('settings.xt.override.confirm_off', 'To keep one subject as drafts, pause it in Publishing controls. You can turn this off here at any time.'),
                ].join('\n\n');
                const ok = await window.kazmaConfirm({
                    title: unrestricted ? _k('settings.xt.unrestricted', 'Unrestricted') : _k('settings.xt.override.confirm_title', 'Reply to everyone automatically?'),
                    message: message,
                    checkbox: restrictions.length ? root.t('settings.xt.clear_filters') : '',
                    confirmText: _k('settings.xt.override.confirm_yes', 'Turn on at my own risk'),
                    danger: true,
                });
                if (restrictions.length) {
                    if (!ok?.ok) return;
                    clearFilters = !!ok.checked;
                } else if (!ok) return;
            }
            this.xOverrideBusy = true;
            try {
                const resp = await fetch('/api/x/reply/owner-override', {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    credentials: 'same-origin',
                    body: JSON.stringify(enable
                        ? { enabled: true, confirm: true, acknowledgement: X_OVERRIDE_ACKNOWLEDGEMENT,
                            unrestricted, unrestricted_version: '2026-12-19.2',
                            clear_filters_at: clearFilters ? revision : null }
                        : { enabled: false }),
                });
                const data = await resp.json().catch(function () { return {}; });
                if (!resp.ok || data.ok !== true) {
                    const lines = window.kazmaErrorLines(data);
                    showToast(lines.length ? lines.join(' · ') : _k('settings.int.save_failed_2', 'Save failed'), 'error');
                    return;
                }
                // What the server holds now, and the hold it decides with it;
                // the rest of the form (and its unsaved edits) stays as it is.
                if (clearFilters && data.saved_filters) {
                    const baseline = JSON.parse(this.xReplySavedSignature);
                    for (const [key, value] of [['trigger', ''], ['summoner_policy', 'anyone']]) {
                        if (this.xReply[key] === baseline.values[key]) this.xReply[key] = value;
                        baseline.values[key] = value;
                    }
                    this.xReplySavedSignature = JSON.stringify(baseline);
                }
                ['readiness', 'limited_values', 'limit_ranges', 'capacity', 'saved_filters', 'settings_revision', 'reply_holds', 'owner_override', 'auto_owner_override', 'auto_qualification_hold', 'auto_qualification_hold_code',
                    'live_reason', 'live_reason_code', 'live_reason_values'].forEach((field) => {
                    if (field in data) this.xReply[field] = data[field];
                });
                showToast(enable
                    ? _k('settings.xt.override.turned_on', 'Review rules saved. Reply mode and audience still apply.')
                    : _k('settings.xt.override.turned_off', 'The override is off. Kazma’s own limits apply again.'),
                    enable ? 'warning' : 'success');
            } catch (e) {
                showToast(_k('settings.int.save_failed_2', 'Save failed') + ': ' + e.message, 'error');
            } finally {
                this.xOverrideBusy = false;
            }
        },

        // Is auto-reply going to do anything, and if not why: the server's
        // code (live_reason_code) and values, worded here. For a policy
        // error this is only the lead-in; the errors themselves are the
        // server's diagnostics, shown beside it as they are.
        xReplyLiveReason() {
            const state = this.xReply.readiness;
            if (state) {
                if (state.mode !== 'auto') return root.t('settings.xt.' + state.mode);
                if (state.automatic) return root.t('settings.xt.ready');
                return root.t(state.stops?.[0]?.key || 'settings.xt.auto_saved_held');
            }
            const values = this.xReply.live_reason_values || {};
            const mode = values.mode === 'auto'
                ? _k('settings.xt.mode_name.auto', 'auto')
                : _k('settings.xt.mode_name.draft', 'draft');
            switch (this.xReply.live_reason_code) {
                case 'connector_not_ready':
                    return _k('settings.xt.reason.connector_not_ready', 'X is not posting-ready. Save and test credentials in Account and keys.');
                case 'disabled':
                    return _k('settings.xt.reason.disabled', 'Auto-reply is OFF. Choose Draft or Auto and apply changes.');
                case 'mode_off':
                    return _k('settings.xt.reason.mode_off', "Mode is 'off'. Pick draft or auto, then press Save.");
                case 'policy_errors':
                    return _k('settings.xt.reason.policy_errors', 'Subject policy needs correction before drafting:');
                case 'no_summoners':
                    return _k('settings.xt.reason.no_summoners', 'No trusted handles saved, so nobody can summon it.');
                case 'poller_stopped':
                    return _k('settings.xt.reason.poller_stopped', 'Saved and live in {mode} mode, but the mentions poller is not running — Save again to start it, or restart Kazma. /x roast works meanwhile.', { mode: mode });
                case 'auto_held':
                    return _k('settings.xt.reason.auto_held', 'Mentions poller running; automatic publishing held. {hold}', { hold: this.xReplyHoldText() });
                case 'all_reviewed':
                    return _k('settings.xt.reason.all_reviewed', 'Mentions poller running; every subject requires review before publishing.');
                case 'voice_only':
                    return _k('settings.xt.reason.voice_only', 'Live in {mode} mode, poller running, voice-only — no subjects, emoji picks the tone.', { mode: mode });
                case 'live': {
                    const n = Number(values.n) || 0;
                    if (typeof root.kazmaCount === 'function') {
                        return root.kazmaCount('settings.xt.reason.live', n, { mode: mode });
                    }
                    return _k('settings.xt.reason.live.other', 'Live in {mode} mode, poller running, {n} subjects.', { mode: mode, n: n });
                }
                default:
                    return '';
            }
        },

        async loadXReplyLibraries() {
            await this._loadList('xReplyLibraries', this._fetch('/api/kb/libraries'),
                loaded => { this.xReplyLibrariesLoaded = loaded; }, data => {
                const libs = data.libraries;
                if (!Array.isArray(libs) || !libs.every(l => l && typeof l.id === 'string' && l.id)) return null;
                const saved = (this.xReply.knowledge_library || '').trim();
                if (saved && !libs.some(l => l.id === saved)) {
                    return [{ id: saved, name: saved, chunk_count: 0 }, ...libs];
                }
                return libs;
            });
        },

        xMatchesAccount(s) {
            const handle = (this.xStatus.verified_username || '').toLowerCase();
            return !this.xReply.subjects.some(card => card.account_voice) &&
                [s.target, ...(s.match || [])].some(name => {
                    const key = (name || '').toLowerCase().replace(/^@/, '').trim();
                    return key && (handle === key || handle === key + 'ai');
                });
        },

        async xSuggestFacts(s, i) {
            const subject = this.xReplySubjectPayload()[i];
            s._suggestion = '';
            s._suggesting = true;
            try {
                const resp = await fetch('/api/x/reply/preview', {
                    method:'POST', credentials:'same-origin',
                    headers:{'Content-Type':'application/json','X-Requested-With':'XMLHttpRequest'},
                    body:JSON.stringify({subject, suggest_facts:true})
                });
                const data = await resp.json();
                if (!resp.ok || !data.ok) throw Error();
                if (JSON.stringify(subject) !== JSON.stringify(this.xReplySubjectPayload()[i])) return;
                s._suggestion = data.suggestion;
                if (!s._suggestion) window.showToast(window.t('x_studio.account_empty'), 'info');
            } catch {
                window.showToast(window.t('common.request_failed'), 'error');
            } finally {
                s._suggesting = false;
            }
        },

        xReplyAddSubject() {
            const needsLibrary = this.xJobDefaults(this.xSetupJob)?.needsLibrary;
            this.xReply.subjects.push({
                schema_version: 2, revision: 1, target: '', aliases: [], exclusions: [], scope: '',
                exceptions: [], allowed_moods: [], allow_draft: true, allow_auto: false,
                evidence_policy: '', evidence_max_age_days: 30, required_checks: ['context', 'target', 'stance', 'evidence', 'safety'],
                fixed_rules: {}, id: 'subject_' + (root.kazmaRandomId ? root.kazmaRandomId() : crypto.randomUUID()).replace(/-/g, '').slice(0, 20),
                match: [], view: '', mood: 'professional', side: 'support', register: '',
                reply_style: {}, libraries: [], account_voice: '', account_facts: '', _advanced: false, _newCard: true,
                hard_lines: [], examples: [], _matchText: '', _hardText: '', _exText: '',
            });
            this.xReplyOpen = this.xReply.subjects.length - 1;
            if (needsLibrary) Object.assign(this.xReply.subjects[this.xReplyOpen],
                { side: 'informative', evidence_policy: 'required', mood: this.xSetupJob === 'support' ? 'supportive' : 'professional' });
        },

        xFixedInvalid(row) {
            return !row._fixedReset && !!this.xReply.invalid_rules?.includes(row.id || null);
        },

        xFixedText(row, key) {
            const lines = row.fixed_rules?.[key];
            return Array.isArray(lines) ? lines.join('\n') : '';
        },

        xFixedSet(row, key, value) {
            row._fixedError = null;
            const rules = {...row.fixed_rules};
            if (!key) {
                row._fixedReset = true;
                row._wordLines = row._siteLines = null;
                row.fixed_rules = {};
                return;
            }
            if (typeof value === 'string') {
                if (value || key === 'words') rules[key] = value.split('\n');
                else rules[key] = undefined;
            } else if (value) {
                rules[key] = key === 'words' ? row._wordLines || [''] : true;
                if (key === 'no_links' && row._siteLines) {
                    rules.allowed_sites = row._siteLines.length ? row._siteLines : undefined;
                }
            } else {
                if (key === 'words') row._wordLines = rules.words;
                const saved = JSON.parse(this.xReplySavedSignature || '{}');
                const original = row._fixedReset ? {} :
                    (row.id ? saved.subjects?.find(s => s.id === row.id) : saved.values)?.fixed_rules;
                if (key === 'no_links') {
                    row._siteLines = rules.allowed_sites ?? [];
                    if (original?.allowed_sites) rules.allowed_sites = original.allowed_sites;
                    else rules.allowed_sites = undefined;
                }
                if (original?.[key] === false || original?.[key]?.length === 0) rules[key] = original[key];
                else rules[key] = undefined;
            }
            // An undefined entry is omitted from JSON but keeps its place if
            // switched back on. The form compares its saved JSON in key order.
            row.fixed_rules = rules;
        },

        _xTrimFixedRules(rules) {
            if (!rules || typeof rules !== 'object') return rules;
            const copy = {...rules};
            for (const key of ['words', 'allowed_sites']) {
                if (!Array.isArray(copy[key])) continue;
                const list = copy[key].slice();
                while (list.length > 1 && typeof list[list.length - 1] === 'string' && !list[list.length - 1].trim()) list.pop();
                copy[key] = list;
            }
            return copy;
        },

        xFixedChanges(subjects, cardsOnly = false) {
            const saved = JSON.parse(this.xReplySavedSignature || '{}');
            const changed = (current, old) => JSON.stringify(current) !== JSON.stringify(old);
            const prior = new Map((saved.subjects || []).map(s => [s.id, s.fixed_rules]));
            const result = {subjects: subjects.map(card => {
                const copy = {...card};
                const original = prior.has(card.id) ? prior.get(card.id) : {};
                const rules = this._xTrimFixedRules(copy.fixed_rules);
                if (!changed(rules, original)) delete copy.fixed_rules;
                else copy.fixed_rules = rules;
                return copy;
            })};
            const top = this._xTrimFixedRules(this.xReply.fixed_rules);
            if (!cardsOnly && changed(top, saved.values?.fixed_rules)) {
                result.fixed_rules = top;
            }
            return result;
        },

        xFixedRefusal(issue, snapshot) {
            if (!issue || snapshot !== this.xReplySettingsSnapshot()) return false;
            const row = issue.card === null ? this.xReply : this.xReply.subjects[issue.card];
            const key = issue.field === 'words' ? 'settings.xt.fixed_word_error' : 'settings.xt.fixed_site_error';
            const message = root.t(key).replace('{line}', issue.line);
            row._fixedError = {field:issue.field, message};
            this.xReplyProblems = [row.target ? row.target + ' · ' + message : message];
            showToast(this.xReplyProblems[0], 'error');
            return true;
        },

        xReplySettingsSnapshot() {
            const keys = ['enabled', 'mode', 'max_posts_per_day', 'max_posts_per_month', 'summoners', 'trigger', 'max_replies_per_day',
                'max_replies_per_target_per_day', 'max_replies_per_thread', 'cooldown_per_thread_s', 'min_target_followers',
                'poll_interval_s', 'summoner_policy', 'allow_emoji_mood', 'stance_check', 'unmatched',
                'use_knowledge', 'knowledge_library', 'open_thread_marker', 'close_thread_marker', 'reply_style',
                'post_length', 'fixed_rules'];
            return JSON.stringify({ values: Object.fromEntries(keys.map(key => [key, this.xReply[key]])),
                summoners: this.xReplySummonersText, references: this.xReplyReferencesText,
                editorial: this.xEditorial || [],
                jobs: this.xJobSignature(),
                subjects: this.xReplySubjectPayload(), ai: this.xReplyAIConfigPayload() });
        },

        xChangedLabels() {
            return ['mode','limits','subjects','voice','job'].filter(k => this.xSectionDirty(k))
                .map(k => root.t('settings.xt.editor_' + k)).join(' · ');
        },

        xReplyHasChanges() {
            return !!this.xReplySavedSignature && this.xReplySavedSignature !== this.xReplySettingsSnapshot();
        },

        xReplySetTarget(s, value) {
            s.target = value;
            // Only a newly created empty card follows its explicitly typed target.
            // Existing routing vocabularies are never silently changed.
            if (s._newCard && !s._routingEdited) {
                s.match = value.trim() ? [value.trim()] : [];
                s._matchText = s.match.join(', ');
            }
        },

        xReplyOverrideStyle(s, enabled) {
            s._customStyle = enabled;
            if (!enabled) s.reply_style = {};
        },

        xResolvedStyle() {
            const card = this.xReply.subjects?.[this.xReplyOpen];
            const style = card ? this.xCardStyle(card) : this.xReply.reply_style;
            if (!style?.language || !style.length) return '';
            return [root.t('settings.xt.style_' + style.language),style.dialect,
                root.t('settings.xt.style_' + style.length)].filter(Boolean).join(' · ');
        },

        xCardStyle(s) {
            const general = this.xReply.reply_style;
            return new Proxy(s.reply_style, {
                get(target, key) {
                    if (key === 'length' && general.length_for_all) return general.length;
                    return Object.hasOwn(target,key) ? target[key] : general[key];
                },
                set(target,key,value) {
                    if (value === general[key]) delete target[key];
                    else target[key] = value;
                    return true;
                }
            });
        },

        xSubjectName(id) {
            const card = this.xReply.subjects.find(item => item.id === id)
                || (this.xReplyPolicyBaseline || []).find(item => item.id === id);
            return card ? card.target || root.t('settings.xt.unnamed') : root.t('x_studio.xi_missing');
        },

        xReplyPolicyChanges() {
            const before = new Map((this.xReplyPolicyBaseline || []).map(card => [card.id, card]));
            const after = new Map(this.xReplySubjectPayload().map(card => [card.id, card]));
            return Array.from(new Set([...before.keys(), ...after.keys()])).flatMap(id => {
                const old = before.get(id), next = after.get(id);
                if (!old || !next) {
                    const describe = card => JSON.stringify(card || null, (key, value) => key === 'id' ? undefined : value, 2);
                    return [{ id, fields: !old ? 'added' : 'removed', before: describe(old), after: describe(next) }];
                }
                const fields = Array.from(new Set([...Object.keys(old), ...Object.keys(next)]))
                    .filter(key => key !== 'revision' && JSON.stringify(old[key]) !== JSON.stringify(next[key]));
                return fields.length ? [{ id, fields: fields.join(', '),
                    before: JSON.stringify(Object.fromEntries(fields.map(key => [key, old[key]])), null, 2),
                    after: JSON.stringify(Object.fromEntries(fields.map(key => [key, next[key]])), null, 2) }] : [];
            });
        },

        xReplyExportPolicy() {
            const documentBody = { schema_version: 1, settings_revision: Number(this.xReply.settings_revision) || 0,
                subjects: this.xReplySubjectPayload() };
            const url = URL.createObjectURL(new Blob([JSON.stringify(documentBody, null, 2)], { type: 'application/json' }));
            const link = document.createElement('a');
            link.href = url; link.download = 'x-subject-policy.json'; link.click();
            URL.revokeObjectURL(url);
        },

        async xReplyImportPolicy(event) {
            const input = event.target, file = input.files && input.files[0];
            if (!file || this.xReplySaving || this.xReplyLoading) return;
            this.xReplyLoading = true;
            try {
                if (file.size > 256000) throw new Error('Policy file exceeds 256 KB.');
                const incoming = JSON.parse(await file.text());
                const saved = JSON.parse(this.xReplySavedSignature || '{}').subjects || [];
                const prior = new Map([...saved, ...this.xReply.subjects].map(card => [card.id, card.fixed_rules]));
                incoming.editor_ids = [...prior.keys()].filter(Boolean);
                const response = await fetch('/api/x/reply/policy/validate', {
                    method: 'POST', credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify(incoming),
                });
                const data = await response.json();
                if (!response.ok || !data.ok) {
                    this.xReplyProblems = response.status === 409 ? [root.t('settings.xt.stale_settings')] : window.kazmaErrorLines(data);
                    throw new Error(this.xReplyProblems[0] || 'Invalid policy file.');
                }
                // Older policy files omit rules. Keep each matching subject's current choices.
                this.xReply.subjects = data.subjects.map((card, i) => {
                    const id = data.matches?.[i] || card.id;
                    const rules = prior.has(id) ? prior.get(id) : {};
                    return {...card, id, fixed_rules: card.fixed_rules ?? rules};
                });
                this.xReply.mode = 'draft';
                this.xReplyPolicyStaged = true;
                this.xReplyOpen = null;
                showToast(_k('settings.xt.policy_staged', 'Imported policy is staged. Review changes before saving; automatic permission is disabled.'), 'warning');
            } catch (error) {
                showToast(error.message, 'error');
            } finally {
                input.value = '';
                this.xReplyLoading = false;
            }
        },

        // A model's words in the X model list: marked when the provider's
        // location does not serve it (x_api model_options `unserved`).
        xReplyAIModelLabel(model) {
            const provider = (this.xReply.ai || {}).provider || '';
            const row = (this.xReply.ai_options || []).find(function (p) { return p.provider === provider; });
            if (!row || (row.unserved || []).indexOf(model) < 0) return model;
            return model + ' · ' + window.kazmaT('common.ui.model_not_served_here', "not served at this provider's location");
        },

        xReplyAIModels() {
            const provider = (this.xReply.ai || {}).provider || '';
            const row = (this.xReply.ai_options || []).find(function (p) { return p.provider === provider; });
            return row ? (row.models || []) : [];
        },

        // The model is typed when "Another model" was chosen, or when the
        // saved model is not one the provider lists.
        xReplyAIModelTyping() {
            const model = String((this.xReply.ai || {}).model || '');
            return !!this.xReplyAIModelTyped || (!!model && this.xReplyAIModels().indexOf(model) < 0);
        },

        // The drop-down's choice: "" (none yet), "m:<model>", or "other".
        xReplyPickModel(value) {
            if (!this.xReply.ai) this.xReply.ai = { selection: 'specific', provider: '', model: '' };
            if (value === 'other') {
                this.xReplyAIModelTyped = true;
                this.xReply.ai.model = '';
                const box = typeof document !== 'undefined' ? document.getElementById('xr-ai-model-name') : null;
                if (box && this.$nextTick) this.$nextTick(() => box.focus());
                return;
            }
            this.xReplyAIModelTyped = false;
            this.xReply.ai.model = String(value || '').replace(/^m:/, '');
        },

        xReplyAIConfigPayload() {
            const settings = Object.assign({}, this.xReply.ai);
            if (this.xReplyRoleBindings && Object.keys(this.xReplyRoleBindings).length) {
                settings.roles = Object.assign({}, settings.roles);
                Object.keys(this.xReplyRoleBindings).forEach(role => {
                    delete settings.roles[role];
                    const pair = this.xReplyRoleBindings[role];
                    if (pair.selection !== 'inherit') settings.roles[role] = Object.assign({}, pair);
                });
            }
            return settings;
        },

        xReplyRemoveSubject(i) {
            this.xReply.subjects.splice(i, 1);
            if (this.xReplyOpen === i) this.xReplyOpen = null;
        },

        // Keywords / hard lines / examples are edited as comma- or
        // newline-separated text because a chip editor is more UI than this
        // earns. Split on newline first so a multi-line example survives.
        _xSplit(raw, multiline) {
            if (!raw) return [];
            const parts = multiline ? String(raw).split(/\n+/) : String(raw).split(/[,\n]+/);
            return parts.map(function (s) { return s.trim(); }).filter(Boolean);
        },

        xReplySubjectPayload() {
            const self = this;
            return this.xReply.subjects.map(function (s) {
                const card = {
                    id: (s.id || '').trim(),
                    match: s._matchText !== undefined ? self._xSplit(s._matchText, false) : (s.match || []),
                    view: s.view || '',
                    mood: s.mood || 'dry',
                    side: s.side || '',
                    register: s.register || '',
                    hard_lines: s._hardText !== undefined ? self._xSplit(s._hardText, true) : (s.hard_lines || []),
                    examples: s._exText !== undefined ? self._xSplit(s._exText, true) : (s.examples || []),
                };
                ['schema_version', 'revision', 'target', 'aliases', 'exclusions', 'scope', 'exceptions',
                 'allowed_moods', 'allow_draft', 'allow_auto', 'evidence_policy', 'evidence_max_age_days', 'required_checks',
                 'counterexamples', 'owner', 'change_reason', 'reply_style', 'libraries', 'account_voice', 'account_facts', 'fixed_rules'].forEach(function (key) {
                    if (s[key] !== undefined) card[key] = s[key];
                });
                return card;
            });
        },

        async saveXSubjectsOnly() {
            if (!this.xReply.can_edit_subjects || !this.xReplyLoaded || this.xReplySaving ||
                this.xReplyLoading || this.xReplyPolicyStaged) return;
            if (typeof kazmaInstallSettings === 'function' && !kazmaInstallSettings()) return;
            const subjects = this.xReplySubjectPayload();
            const revision = this.xReply.settings_revision;
            const snapshot = JSON.stringify(subjects);
            const requested = this.xReplySettingsSnapshot();
            const baseline = JSON.parse(this.xReplySavedSignature);
            this.xReplySaving = true;
            this.xReplyProblems = [];
            try {
                const resp = await fetch('/api/x/reply/subjects', {
                    method: 'PUT', credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify({ expected_revision: revision, ...this.xFixedChanges(subjects, true) })
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok || !Array.isArray(data.subjects)) {
                    if (this.xFixedRefusal(data.fixed_error, requested)) return;
                    const lines = resp.status === 409 ? [root.t('settings.xt.stale_settings')] : window.kazmaErrorLines(data);
                    this.xReplyProblems = lines.length ? lines : [root.t('common.request_failed')];
                    showToast(this.xReplyProblems[0], 'error');
                    return;
                }
                if (this.xReply.settings_revision !== revision) {
                    showToast(root.t('settings.xt.preview_changed'), 'warning');
                    return;
                }
                if (!this.xAcceptSave(data, revision, {})) return;
                this.xReplyPolicyBaseline = JSON.parse(JSON.stringify(data.subjects));
                if (snapshot === JSON.stringify(this.xReplySubjectPayload())) {
                    this.xReply.subjects = data.subjects;
                    this.xReply.invalid_rules = data.invalid_rules;
                    baseline.subjects = this.xReplySubjectPayload();
                } else baseline.subjects = JSON.parse(snapshot);
                this.xReplySavedSignature = JSON.stringify(baseline);
                showToast(root.t('settings.xt.subjects_saved'), 'success');
            } catch (error) {
                showToast(root.t('common.request_failed'), 'error');
            } finally { this.xReplySaving = false; }
        },

        // What the server would refuse in this form, said before anything is
        // sent. ReplyConfigBody's job review (jobs.Review), notes
        // (editorial.Note) and subjects (SubjectBody) are strict: a job
        // limit changed with no job chosen, a note without a date or text,
        // an emptied evidence age came back as a 422 (2026-12-17).
        xLimitMax(key) {
            const high = this.xReply.limit_ranges?.[key]?.[1];
            return key === 'max_replies_per_target_per_day' && this.xReply.max_replies_per_day
                ? Math.min(high, this.xReply.max_replies_per_day) : high;
        },

        xLimitProblems() {
            const names = ['settings.x_max_day','settings.x_max_month','settings.xt.max_day','settings.xt.max_account','settings.xt.max_thread',
                'settings.xt.cooldown','settings.xt.min_followers','settings.xt.poll'];
            return Object.entries(this.xLimitFields()).flatMap(([key,value]) => {
                const range = this.xReply.limit_ranges?.[key];
                if (!range) return Number.isInteger(value) ? [] : [root.t('settings.xt.setup_limits')];
                const high = this.xLimitMax(key);
                return Number.isInteger(value) && value >= range[0] && value <= high ? [] :
                    [root.t(names[this.xLimitKeys().indexOf(key)]) + ' · ' + root.t('settings.xt.limit_range')
                        .replace('{low}', key === 'poll_interval_s' ? range[0] / 60 : range[0])
                        .replace('{high}', key === 'poll_interval_s' ? high / 60 : high)];
            });
        },

        xReplyFormProblems() {
            const problems = this.xLimitProblems();
            if (this.xJobChanged()) {
                const limits = this.xJobLimits || {};
                let known = [];
                try { known = Object.keys(JSON.parse(this.xJobBaseline).limits || {}); } catch { known = []; }
                if (!this.xJobActive || !Object.hasOwn(limits, this.xJobActive)) {
                    problems.push(_k('settings.xt.job_choose_first', 'Choose the active reply job first: a limit changes only for a chosen job.'));
                } else if (Object.keys(limits).sort().join() !== known.sort().join() ||
                    Object.values(limits).some(level => level !== 'draft' && level !== 'qualified')) {
                    problems.push(_k('settings.xt.job_reload', 'Verify the connected account and reload settings to review job permissions.'));
                }
            }
            if (JSON.stringify(this.xEditorial || []) !== (this.xEditorialBaseline || '[]')) {
                const isDay = value => /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(String(value || '')) &&
                    !Number.isNaN(Date.parse(value + 'T00:00:00Z'));
                (this.xEditorial || []).forEach((note, i) => {
                    const vars = { index: i + 1 };
                    if (!String(note.title || '').trim()) problems.push(_k('x_studio.note_needs_title', 'Approved note {index}: add a title.', vars));
                    if (!String(note.text || '').trim()) problems.push(_k('x_studio.note_needs_text', 'Approved note {index}: add the public text.', vars));
                    if (!isDay(note.day) || !isDay(note.through)) {
                        problems.push(_k('x_studio.note_needs_dates', 'Approved note {index}: choose both the publication date and the valid-through date.', vars));
                        return;
                    }
                    const days = (Date.parse(note.through + 'T00:00:00Z') - Date.parse(note.day + 'T00:00:00Z')) / 86400000;
                    if (days < 0 || days >= 366 || note.day < '1971-01-01' || note.through > '2099-12-31') {
                        problems.push(_k('x_studio.note_dates_range', 'Approved note {index}: the valid-through date must be on or after the publication date and within one year.', vars));
                    }
                });
            }
            (this.xReply.subjects || []).forEach((s, i) => {
                const age = s.evidence_max_age_days;
                if (age !== undefined && !(Number.isInteger(age) && age >= 1 && age <= 3650)) {
                    problems.push(_k('settings.xt.subject_age_invalid', 'Subject {name}: the maximum evidence age must be a whole number of days from 1 to 3650.',
                        { name: String(s.target || i + 1) }));
                }
            });
            return problems;
        },

        // The notes as the server reads them: the words a person typed,
        // without the spaces around them (editorial.Note refuses those).
        xEditorialPayload() {
            return (this.xEditorial || []).map(({id, kind, title, text, day, through}) =>
                ({id, kind, title: String(title || '').trim(), text: String(text || '').trim(), day, through}));
        },

        xAcceptSave(data, revision, fields) {
            if (data.settings_revision > revision + 1) {
                // Stored, and another tab saved right after it.
                this.xReplyProblems = [root.t('settings.xt.saved_then_changed')];
                return false;
            }
            if (data.settings_revision !== revision + 1 ||
                Object.entries(fields).some(([key, value]) => data[key] !== value)) {
                this.xReplyProblems = [root.t('settings.xt.stale_settings')];
                return false;
            }
            this.xReply.settings_revision = data.settings_revision;
            this.xReply.limited_values = data.limited_values || {};
            for (const key of ['capacity','limit_ranges','readiness','reply_holds','saved_filters',
                'live_reason_code','live_reason_values','poller_running','can_draft']) {
                if (key in data) this.xReply[key] = data[key];
            }
            return true;
        },

        async xSaveLimits() {
            if (this.xReplySaving || !this.xReplyLoaded) return;
            this.xReplyProblems = this.xLimitProblems();
            if (this.xReplyProblems.length) return;
            const fields = this.xLimitFields();
            const revision = this.xReply.settings_revision;
            this.xReplySaving = true;
            this.xReplyProblems = [];
            try {
                const resp = await fetch('/api/x/reply', {method:'PUT', credentials:'same-origin',
                    headers:{'Content-Type':'application/json','X-Requested-With':'XMLHttpRequest'},
                    body:JSON.stringify({expected_revision:this.xReply.settings_revision, limits_only:true, ...fields})});
                const data = await resp.json();
                if (!resp.ok || !data.ok) {
                    this.xReplyProblems = resp.status === 409 ? [root.t('settings.xt.stale_settings')] : window.kazmaErrorLines(data);
                    return;
                }
                if (!this.xAcceptSave(data, revision, fields)) return;
                const saved = JSON.parse(this.xReplySavedSignature);
                Object.assign(saved.values, fields);
                this.xReplySavedSignature = JSON.stringify(saved);
                showToast(root.t('settings.xt.limits_saved'), 'success');
            } catch (error) { this.xReplyProblems = [root.t('common.request_failed')]; }
            finally { this.xReplySaving = false; }
        },

        xLimitKeys() {
            return ['max_posts_per_day','max_posts_per_month','max_replies_per_day',
                'max_replies_per_target_per_day','max_replies_per_thread','cooldown_per_thread_s','min_target_followers','poll_interval_s'];
        },

        xLimitFields() {
            return Object.fromEntries(this.xLimitKeys().filter(k => k in this.xReply &&
                this.xReply.limited_values?.[k]?.effective !== this.xReply[k]).map(k => {
                const raw = this.xReply[k];
                return [k, typeof raw === 'string' && /^[0-9]+$/.test(raw) ? Number(raw) : raw];
            }));
        },

        async saveXReply() {
            if (this.xReplySaving || this.xReplyLoading || this.xReplyLoaded === false) return;
            if (this.xSetupStep && this.xReply.mode === 'auto') return;
            this.xReplySaving = true;
            this.xReplyProblems = [];
            try {
                const blocked = this.xReplyFormProblems();
                if (blocked.length) {
                    this.xReplyProblems = blocked;
                    showToast(blocked.join(' · '), 'error');
                    return;
                }
                const before = this.xReplySettingsSnapshot();
                const version = this.xReply.settings_revision;
                let jobReview;
                if (this.xJobChanged()) {
                    if (!this.xEditorialReady()) throw Error(root.t('settings.xt.job_reload'));
                    if (this.xReply.mode === 'auto') throw Error(root.t('settings.xt.job_separate'));
                    jobReview = {account:this.xEditorialAccount,approved:true,...JSON.parse(this.xJobSignature())};
                    const list = Object.entries(jobReview.limits).map(([job,level]) =>
                        root.t('settings.xt.job_' + job) + ' · ' + root.t('settings.xt.job_limit_' + level));
                    const message = [jobReview.account,root.t('settings.xt.job_' + jobReview.active),
                        root.t('settings.xt.job_help'),...list].join('\n');
                    if (!await root.kazmaConfirm({title:root.t('settings.xt.job_review'), message, danger:true})) return;
                }
                let review;
                if (JSON.stringify(this.xEditorial || []) !== (this.xEditorialBaseline || '[]')) {
                    if (!this.xEditorialReady()) throw Error(root.t('x_studio.editorial_reload'));
                    review = {account:this.xEditorialAccount,approved:true,notes:this.xEditorialPayload()};
                    const message = [root.t('x_studio.editorial_confirm') + ' ' + review.account,
                        ...review.notes.map(n => [root.t('x_studio.note_' + n.kind),n.title,n.day,n.through,n.text].join(' · ')),
                        root.t('x_studio.editorial_withdraw')].join('\n\n');
                    if (!await root.kazmaConfirm({title:root.t('x_studio.editorial'), message, danger:true})) return;
                }
                const subjects = JSON.parse(JSON.stringify(this.xReplySubjectPayload()));
                if (this.xReplyPolicyStaged && !await window.kazmaConfirm({
                    title: _k('settings.xt.policy_apply', 'Save reviewed policy in draft mode'),
                    message: this.xReplyPolicyChanges().map(change => this.xSubjectName(change.id) + ': ' + change.fields + '\n' + change.after).join('\n\n'),
                })) return;
                if (before !== this.xReplySettingsSnapshot() || version !== this.xReply.settings_revision ||
                    (jobReview && (!this.xEditorialReady() || jobReview.account !== this.xEditorialAccount)) ||
                    (review && (!this.xEditorialReady() || review.account !== this.xEditorialAccount))) {
                    throw Error(root.t('x_studio.review_changed'));
                }
                if (this.xReplyPolicyStaged) this.xReply.mode = 'draft';
                const requested = this.xReplySettingsSnapshot();
                const fields = this.xLimitFields();
                const resp = await fetch('/api/x/reply', {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    credentials: 'same-origin',
                    body: JSON.stringify({
                        expected_revision: Number(this.xReply.settings_revision) || 0,
                        enabled: !!this.xReply.enabled,
                        ai: this.xReplyAIConfigPayload(),
                        reply_style: this.xReply.reply_style,
                        mode: this.xReply.mode || 'off',
                        summoners: this._xSplit(this.xReplySummonersText, false),
                        trigger: this.xReply.trigger || '',
                        ...fields,
                        summoner_policy: this.xReply.summoner_policy || 'allowlist',
                        allow_emoji_mood: !!this.xReply.allow_emoji_mood,
                        stance_check: !!this.xReply.stance_check,
                        unmatched: this.xReply.unmatched || 'skip',
                        use_knowledge: !!this.xReply.use_knowledge,
                        knowledge_library: this.xReply.knowledge_library || '',
                        open_thread_marker: this.xReply.open_thread_marker || '',
                        close_thread_marker: this.xReply.close_thread_marker || '',
                        drafting_references: this._xSplit(this.xReplyReferencesText, true),
                        editorial_review: review,
                        job_review: jobReview,
                        ...this.xFixedChanges(subjects),
                    }),
                });
                const data = await resp.json().catch(function () { return {}; });
                if (!resp.ok || data.ok !== true) {
                    if (this.xFixedRefusal(data.fixed_error, requested)) return;
                    const lines = resp.status === 409 ? [root.t('settings.xt.stale_settings')] : window.kazmaErrorLines(data);
                    // The server could not read what this page sent: a tab
                    // opened before an update sends the old form.
                    if (resp.status === 422 && root.KazmaBuildWatch && typeof root.KazmaBuildWatch.outdated === 'function' &&
                        await root.KazmaBuildWatch.outdated().catch(() => false)) {
                        lines.unshift(_k('common.outdated_page', 'This page is from an earlier version of Kazma. Reload the page, then try again.'));
                    }
                    this.xReplyProblems = lines.length ? lines : [_k('settings.int.save_failed_2', 'Save failed')];
                    showToast(this.xReplyProblems.join(' · '), 'error');
                    return;
                }
                if (!this.xAcceptSave(data, Number(version) || 0, fields)) return;
                const editedDuringSave = requested !== this.xReplySettingsSnapshot();
                this.xReadEditorial(data.editorial, editedDuringSave);
                this.xReadJobs(data.jobs, editedDuringSave);
                if (!editedDuringSave) {
                    Object.assign(this.xReply, {_fixedReset:false, _fixedError:null, _wordLines:null, _siteLines:null}, data);
                    this.xReplySummonersText = (data.summoners || []).join(', ');
                    this.xReplyReferencesText = (data.drafting_references || []).join('\n');
                }
                this.xReplyPolicyBaseline = JSON.parse(JSON.stringify(data.subjects || []));
                this.xReplyPolicyStaged = false;
                this.xReplySavedSignature = editedDuringSave ? requested : this.xReplySettingsSnapshot();
                // Warnings are advisory (e.g. anyone + auto, a reference
                // file that is missing): the save succeeded, the operator
                // should know. Kept on the page beside Save, not only toasted.
                this.xReplyWarnings = (Array.isArray(data.warnings) ? data.warnings : []).filter(w => typeof w === 'string' && w);
                this.xReplyWarnings.forEach(function (w) { showToast(w, 'warning'); });
                if (data.poller_running) {
                    showToast(_k('settings.int.auto_reply_saved_mentions_poller', 'Auto-reply saved. Mentions poller is live.'), 'success');
                } else if (data.restart_required_for_poller) {
                    showToast(_k('settings.int.saved_restart_kazma_to_start', 'Saved. Restart Kazma to start the mentions poller.'), 'warning');
                } else {
                    showToast(_k('settings.int.auto_reply_settings_saved', 'Auto-reply settings saved.'), 'success');
                }
            } catch (e) {
                showToast(_k('settings.int.save_failed', 'Save failed: ') + e.message, 'error');
            } finally {
                this.xReplySaving = false;
            }
        },

        // The point of the panel: see what a view produces before it ships.
        // Publishes nothing and records nothing, so it can be run as many
        // times as it takes to get the voice right.
        xReplyPreviewPayload(compareSaved = false) {
            return { parent_text: this.xReplyPreview.text, compare_saved: compareSaved,
                reply_style: this.xReply.reply_style, ai: this.xReplyAIConfigPayload(),
                parent_handle: this.xReplyPreview.handle, subject_id: this.xReplyPreview.subject_id,
                mood: this.xReplyPreview.mood,
                subject: (this.xReplyOpen !== null && this.xReply.subjects[this.xReplyOpen])
                    ? this.xReplySubjectPayload()[this.xReplyOpen] : null };
        },

        xReplyExample(kind) {
            const subject = this.xReply.subjects[this.xReplyOpen];
            const target = subject?.target || _k('settings.xt.example_target', 'this proposal');
            const examples = {
                praise: _k('settings.xt.example_praise', 'I think {target} is a good idea.'),
                criticism: _k('settings.xt.example_criticism', 'I disagree with {target}. Its reasoning seems weak to me.'),
                mixed: _k('settings.xt.example_mixed', 'I like parts of {target}, but I disagree with the conclusion.'),
                quoted: _k('settings.xt.example_quoted', 'Someone called {target} perfect. That is their opinion; I disagree.'),
            };
            if (examples[kind]) {
                this.xReplyPreview.text = examples[kind].replace('{target}', target);
                this.xReplyPreview.result = null;
            }
        },

        async testXReplyModel() {
            if (this.xReplyModelTesting) return;
            this.xReplyModelTesting = true;
            this.xReplyModelResult = null;
            const requested = JSON.stringify({ ai: this.xReplyAIConfigPayload(), reply_style: this.xReply.reply_style });
            try {
                const response = await fetch('/api/x/reply/model-test', {
                    method: 'POST', credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: requested,
                });
                const data = await response.json();
                if (requested !== JSON.stringify({ ai: this.xReplyAIConfigPayload(), reply_style: this.xReply.reply_style })) {
                    this.xReplyModelResult = { ok: false, reason: _k('settings.int.preview_stale', 'Settings changed during the preview. Run it again.') };
                    return;
                }
                this.xReplyModelResult = data;
                if (!response.ok) showToast(data.error || _k('settings.int.preview_failed', 'Preview failed'), 'error');
            } catch (error) {
                this.xReplyModelResult = { ok: false, reason: error.message };
            } finally {
                this.xReplyModelTesting = false;
            }
        },

        async runXReplyPreview(compareSaved = false) {
            if (this.xReplyPreview.busy) return;
            if (!this.xReplyPreview.text.trim()) {
                showToast(_k('settings.int.paste_the_post_you_want', 'Paste the post you want a reply to.'), 'error');
                return;
            }
            this.xReplyPreview.busy = true;
            this.xReplyPreview.result = null;
            const requested = JSON.stringify(this.xReplyPreviewPayload(compareSaved));
            const identity = this.xSetupClock;
            try {
                const resp = await fetch('/api/x/reply/preview', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    credentials: 'same-origin',
                    // Send the subject card that is open, so an edit can be
                    // tried before it is saved. Falls back to stored config
                    // when nothing is expanded.
                    body: requested,
                });
                const data = await resp.json().catch(function () { return {}; });
                if (requested !== JSON.stringify(this.xReplyPreviewPayload(compareSaved))) {
                    this.xReplyPreview.result = { ok: false, reason: _k('settings.xt.preview_changed', 'Settings or input changed while drafting. Run the preview again.') };
                    return;
                }
                this.xReplyPreview.result = data;
                if (resp.ok && data.ok && data.draft && identity && identity === this.xSetupClock &&
                    identity.account === this.xStatus.verified_account_id && this.xSetupSeconds === null) {
                    this.xSetupSeconds = Math.ceil((performance.now() - identity.started) / 1000);
                }
                if (!resp.ok && !data.reason) {
                    showToast(data.error || _k('settings.int.preview_failed', 'Preview failed'), 'error');
                }
            } catch (e) {
                showToast(_k('settings.int.preview_failed_2', 'Preview failed: ') + e.message, 'error');
            } finally {
                this.xReplyPreview.busy = false;
            }
        },

        async loadXReplyRecent() {
            try {
                const data = await this._fetch('/api/x/reply/recent?limit=15');
                this.xReplyRecent = (data && data.rows) || [];
            } catch (e) {
                this.xReplyRecent = [];
            }
        },
        };
    };
})(typeof window !== "undefined" ? window : globalThis);
