/* Kazma Skills — Alpine.js app for skills management */

function skillsApp() {
    // Text built here: the catalog's text in the page's language, else the
    // English given; {name} placeholders filled from vars.
    function _k(key, en, vars) {
        if (typeof window.kazmaT === 'function') return window.kazmaT(key, en, vars);
        var s = en;
        if (vars) for (var v in vars) s = s.split('{' + v + '}').join(String(vars[v]));
        return s;
    }
    return {
        tab: 'installed',
        hubQuery: '',
        hubResults: [],
        hubError: '',
        marketError: '',
        marketQuery: '',
        marketResults: [],
        marketResultsLoaded: false,
        marketSearching: false,
        validatePath: '',
        validateResult: null,
        agentSkillSource: '',
        installing: false,

        // One at a time (Enter is not the disabled button); any refusal is said.
        async _install(skillId) {
            if (this.installing) return;
            if (typeof kazmaInstallSettings === 'function' && !kazmaInstallSettings()) return;
            this.installing = skillId;
            try {
                var result = await window.kazmaSave('/api/skills/install', {
                    method: 'POST', body: { skill_id: skillId },
                });
                showToast((result && result.message) || _k('skills.ui.installed', 'Skill installed'), 'success');
                this.agentSkillSource = '';
                location.reload();
            } catch (e) {
                showToast(e && e.status
                    ? _k('skills.ui.install_failed_error', 'Install failed: {error}', { error: e.message })
                    : _k('skills.ui.install_failed', 'Install failed'), 'error');
            } finally {
                this.installing = false;
            }
        },

        async installAgentSkill() {
            var source = (this.agentSkillSource || '').trim();
            if (!source) {
                showToast(_k('skills.ui.enter_repo', 'Enter owner/repo or a GitHub URL'), 'error');
                return;
            }
            await this._install(source);
        },

        // *box* is the switch itself: refused, it goes back to what the server holds.
        async toggleSkill(skillId, box) {
            if (typeof kazmaInstallSettings === 'function' && !kazmaInstallSettings()) return;
            var enabled = !!box.checked;
            box.disabled = true;
            try {
                await window.kazmaSave('/api/skills/toggle', {
                    method: 'POST', body: { skill_id: skillId, enabled: enabled },
                });
                showToast(enabled
                    ? _k('skills.ui.enabled', 'Skill enabled')
                    : _k('skills.ui.disabled', 'Skill disabled'), 'success');
            } catch (e) {
                box.checked = !enabled;
                showToast(e && e.status
                    ? _k('skills.ui.toggle_failed_error', 'Failed to toggle skill: {error}', { error: e.message })
                    : _k('skills.ui.toggle_failed', 'Failed to toggle skill'), 'error');
            } finally {
                box.disabled = false;
            }
        },

        async uninstallSkill(skillId, name) {
            if (!(await window.kazmaConfirm({
                title: _k('skills.ui.uninstall_title', 'Uninstall skill'),
                message: _k('skills.ui.uninstall_message', 'Uninstall this skill? This cannot be undone.'),
                item: name,
                confirmText: _k('skills.ui.uninstall', 'Uninstall'),
                danger: true,
            }))) return;
            try {
                if (typeof kazmaInstallSettings === 'function' && !kazmaInstallSettings()) return;
                const body = await window.kazmaSave('/api/skills/uninstall', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ skill_id: skillId })
                });
                // Only "ok" removed something: "not_found" used to toast
                // "Skill uninstalled" over a skill that was still there.
                if (!body || body.status !== 'ok') {
                    var why = body && body.status === 'not_found'
                        ? _k('skills.ui.reason_not_found', 'this skill is not one Kazma installed. Switch it off instead.')
                        : (body && (body.error || body.status)) || _k('skills.ui.no_answer', 'no answer');
                    showToast(_k('skills.ui.nothing_uninstalled', 'Nothing was uninstalled: {reason}', { reason: why }), 'error');
                    return;
                }
                showToast(_k('skills.ui.uninstalled', 'Skill uninstalled'), 'success');
                location.reload();
            } catch (e) {
                showToast(e && e.status ? _k('skills.ui.uninstall_failed_error', 'Failed to uninstall: {error}', { error: e.message }) : _k('skills.ui.uninstall_failed', 'Failed to uninstall'), 'error');
            }
        },

        async installSkill(skillId) {
            await this._install(skillId);
        },

        async searchHub() {
            // The Hub, Marketplace and Validate tabs are the admin's (the
            // install's skills); a member's page draws none of them.
            if (typeof kazmaInstallSettings === 'function' && !kazmaInstallSettings()) return;
            var asked = this._hubAsked = (this._hubAsked || 0) + 1; // an older answer, come late, is dropped
            this.hubError = '';
            if (!this.hubQuery.trim()) {
                this.hubResults = [];
                return;
            }
            try {
                var resp = await fetch('/api/skills/hub/search?q=' + encodeURIComponent(this.hubQuery));
                var found = await resp.json();
                if (!resp.ok || !Array.isArray(found)) throw new Error();
                if (asked === this._hubAsked) this.hubResults = found;
            } catch (e) {
                if (asked !== this._hubAsked) return;
                this.hubResults = [];
                this.hubError = _k('skills.search_failed', 'Search failed. Please try again.');
            }
        },

        async searchMarketplace() {
            if (typeof kazmaInstallSettings === 'function' && !kazmaInstallSettings()) return;
            var asked = this._marketAsked = (this._marketAsked || 0) + 1;
            var q = (this.marketQuery || '').trim();
            this.marketError = '';
            this.marketResultsLoaded = false;
            if (!q) {
                this.marketResults = [];
                this.marketSearching = false;
                return;
            }
            this.marketSearching = true;
            try {
                var resp = await fetch('/api/skills/marketplace/search?q=' + encodeURIComponent(q));
                var found = await resp.json();
                if (asked !== this._marketAsked) return;
                this.marketResultsLoaded = resp.ok && Array.isArray(found);
                this.marketResults = this.marketResultsLoaded ? found : [];
                if (this.marketResultsLoaded) return;
                if (found && found.error === 'rate_limited') {
                    this.marketError = found.retry_after
                        ? _k('skills.search_wait', 'GitHub allows only a few searches per minute. Try again in {seconds}s.', { seconds: found.retry_after })
                        : _k('skills.search_limit', 'GitHub allows only a few searches per minute. Try again shortly.');
                    return;
                }
                throw new Error();
            } catch (e) {
                if (asked !== this._marketAsked) return;
                this.marketResults = [];
                this.marketError = _k('skills.search_failed', 'Search failed. Please try again.');
            } finally {
                if (asked === this._marketAsked) this.marketSearching = false;
            }
        },

        async installFromMarket(source) {
            if (source) await this._install(source);
        },

        async validateSkill() {
            if (typeof kazmaInstallSettings === 'function' && !kazmaInstallSettings()) return;
            if (!this.validatePath.trim()) return;
            try {
                var resp = await fetch('/api/skills/validate', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ path: this.validatePath })
                });
                var data = null;
                try { data = await resp.json(); } catch (_) { data = null; }
                if (!resp.ok || !data || data.ok === false) {
                    // A refusal says which (FA-249): it came back 200 with a
                    // field this tab did not show, and the tab stayed empty.
                    var code = (data && data.error) || 'failed';
                    this.validateResult = { passed: false, refused: true,
                        errors: [_k('skills.validate_refused.' + code, _k('skills.validate_refused.failed', 'The check could not run.'))] };
                    return;
                }
                this.validateResult = data;
            } catch (e) {
                this.validateResult = { passed: false, refused: true,
                    errors: [_k('skills.validate_refused.failed', 'The check could not run.')] };
            }
        },

        validateStateLabel(state) {
            return _k('skills.validate_state.' + String(state || 'unusable'), String(state || ''));
        }
    };
}
if (typeof window !== "undefined") window.skillsApp = skillsApp;
