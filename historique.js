/** AZ Turf Pro — Historique V39
 * Source unique : /api/archive/historique (export audit, sans tickets internes).
 * Authentification partagée : auth.js / AZAuth.authHeaders().
 * Aucun fallback public ou local susceptible de contourner la protection.
 */
(() => {
  'use strict';
  const API_ARCHIVE = window.azApiUrl('/api/archive/historique?limit=100');
  const API_PERFORMANCE = window.azApiUrl('/api/archive/performance');

  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[c]));
  const nums = v => Array.isArray(v)
    ? v.map(x => typeof x === 'object' && x !== null ? (x.numero ?? x.num ?? '') : x)
        .filter(x => x !== null && x !== undefined && String(x).trim() !== '').map(String)
    : [];
  const text = (v, fallback='-') => v === null || v === undefined || v === '' ? fallback : String(v);

  function dateFr(v) {
    if (!v) return '-';
    const s = String(v).trim();
    if (/^\d{8}$/.test(s)) {
      // Les dates historiques du projet sont principalement au format JJMMAAAA.
      if (/^(?:19|20)\d{6}$/.test(s.slice(4) + s.slice(0,4))) {
        return `${s.slice(0,2)}/${s.slice(2,4)}/${s.slice(4)}`;
      }
      return `${s.slice(6,8)}/${s.slice(4,6)}/${s.slice(0,4)}`;
    }
    const d = new Date(s.replace(' ','T'));
    return Number.isNaN(d.getTime()) ? s : d.toLocaleDateString('fr-FR');
  }

  function nomFavori(v) {
    if (!v) return '-';
    if (typeof v === 'object') {
      const n = v.numero ?? '';
      const nom = v.nom ?? v.name ?? '';
      if (n && nom) return `N°${n} ${nom}`;
      if (n) return `N°${n}`;
      return nom || '-';
    }
    return String(v);
  }

  // Le format audit de archive_export.py expose ces noms de champs.
  function normaliserArchive(c) {
    const course = c.course_json && typeof c.course_json === 'object' ? c.course_json : {};
    const arrivee = c.arrivee_officielle ?? c.arrivee_json ?? course.arrivee ?? [];
    const selection = c.selection_premium ?? c.selection_premium_json ?? course.selection_premium ?? [];
    const favori = c.favori ?? c.favori_json ?? course.favori ?? {};
    return {
      date: c.date_iso ?? c.date_course ?? c.date ?? course.date ?? '',
      reunion: c.reunion_normalisee ?? c.reunion ?? course.reunion ?? '',
      numero: c.course_normalisee ?? c.course_numero ?? course.course_numero ?? course.numero_course ?? '',
      nom: c.nom_course ?? course.course ?? course.nom ?? course.libelle ?? 'Course',
      hippodrome: c.hippodrome ?? course.hippodrome ?? '',
      favori: nomFavori(favori),
      selectionPremium: nums(selection),
      arrivee: nums(arrivee).slice(0,5)
    };
  }

  function authHeaders() {
    if (!window.AZAuth || typeof window.AZAuth.authHeaders !== 'function') {
      throw new Error('Module d’authentification indisponible. Rechargez la page.');
    }
    return { 'Accept':'application/json', ...window.AZAuth.authHeaders() };
  }

  async function getJson(url) {
    const r = await fetch(`${url}${url.includes('?') ? '&' : '?'}t=${Date.now()}`, {
      cache:'no-store', headers:authHeaders()
    });
    if (!r.ok) {
      if (r.status === 401 || r.status === 403) {
        throw new Error('Accès refusé : connectez-vous avec un compte administrateur ou un abonnement Premium actif.');
      }
      throw new Error(`Erreur serveur HTTP ${r.status}`);
    }
    return r.json();
  }

  function renderCourses(courses) {
    const body = document.getElementById('historique-body');
    if (!body) return;
    body.innerHTML = '';
    if (!courses.length) {
      body.innerHTML = '<tr><td colspan="5" class="az-empty">Aucune course archivée dans la base pour le moment.</td></tr>';
      return;
    }
    courses.forEach(c => {
      const identite = `${c.reunion ? esc(c.reunion) + ' ' : ''}${c.numero ? 'N°' + esc(c.numero) : ''}`.trim() || 'Course';
      const hippo = c.hippodrome ? `<br><small>${esc(c.hippodrome)}</small>` : '';
      const arrivee = c.arrivee.length
        ? `<strong class="az-status done">${esc(c.arrivee.join(' - '))}</strong>`
        : '<span class="az-status pending">⏳ En attente</span>';
      body.insertAdjacentHTML('beforeend', `<tr>
        <td>${esc(dateFr(c.date))}</td>
        <td><strong>${identite}</strong><br>${esc(c.nom)}${hippo}</td>
        <td><strong style="color:#08783f">${esc(c.favori)}</strong></td>
        <td><strong style="color:#b8860b;letter-spacing:1px">${esc(c.selectionPremium.length ? c.selectionPremium.join(' - ') : '-')}</strong></td>
        <td>${arrivee}</td>
      </tr>`);
    });
  }

  function pct(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return '0 %';
    return `${Number(v).toFixed(1)} %`;
  }

  async function chargerPerformance() {
    const state = document.getElementById('az-performance-state');
    try {
      const data = await getJson(API_PERFORMANCE);
      if (data?.status !== 'success') throw new Error('Réponse de performance invalide');
      const total = Number(data.courses_analysees ?? data.courses_terminees ?? 0);
      document.getElementById('perf-courses').textContent = total;
      document.getElementById('perf-selection').textContent = pct(data.selection_taux_gagnant);
      document.getElementById('perf-favori').textContent = pct(data.favori_taux);
      document.getElementById('perf-touche').textContent = pct(data.selection_taux_touchee);
      state.textContent = total ? `${total} course(s) terminée(s) évaluée(s).` : 'Aucune course terminée disponible pour le calcul.';
    } catch (e) {
      console.warn('Performances indisponibles :', e);
      state.textContent = e.message;
    }
  }

  async function charger() {
    const body = document.getElementById('historique-body');
    if (body) body.innerHTML = '<tr><td colspan="5">Chargement des courses archivées…</td></tr>';
    try {
      const data = await getJson(API_ARCHIVE);
      if (data?.status !== 'success' || !Array.isArray(data.courses)) {
        throw new Error('Format de réponse de l’archive invalide.');
      }
      renderCourses(data.courses.map(normaliserArchive));
      await chargerPerformance();
    } catch (e) {
      console.error('Chargement historique impossible :', e);
      if (body) body.innerHTML = `<tr><td colspan="5" class="az-empty">${esc(e.message || 'Impossible de charger les courses.')}</td></tr>`;
      const state = document.getElementById('az-performance-state');
      if (state) state.textContent = 'Les indicateurs ne sont pas disponibles.';
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('az-performance-refresh')?.addEventListener('click', charger);
    charger();
  });
})();
