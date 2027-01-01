/* HT STUDIO — Standalone Drafts Screen (#drafts) & 6-Step Platform-Adaptive Studio Controller
 * Reuses HTStudioDrafts & HTStudioComposer storage/API contracts with zero duplication.
 */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const PAGE_SIZE = 12;
  // Synchronized 1-to-1 with control_api/static/data/arabic_msa_rules.json and workers/generators/arabic_language_guard.py
  const EGYPTIAN_MARKERS = new Set(["احنا", "ازاي", "ازيك", "ازيكم", "امتى", "اوي", "ايه", "برضه", "برضو", "بتاع", "بتاعت", "بتاعه", "بتوع", "تقدرش", "دا", "ده", "دلوقت", "دلوقتي", "دي", "عاوز", "عاوزه", "عاوزين", "عايز", "عايزه", "عايزين", "عشان", "علشان", "فين", "كدا", "كده", "لسه", "ليه", "مافيش", "مش", "مفيش", "مقدرش", "هتعمل", "هتشوف", "هتلاقي", "يلا", "ومش", "وعشان", "وعلشان", "وازاي", "وامتي", "ودلوقتي", "ومفيش", "ولسه", "وكده"]);
  const MSA_EXACT_EXCLUSIONS = new Set(["آية", "آيه", "أية", "أيه", "آوي"]);
  const ALLOWED_EGYPTIAN_DIALECT_KEYS = new Set(["egyptian", "egypt", "eg", "ar-eg", "ar_eg", "مصري", "مصريه", "المصريه", "اللهجه المصريه", "عاميه مصريه", "العاميه المصريه"]);
  const SUPPORTED_STATUSES = Object.freeze(['draft', 'scheduled', 'pending_approval', 'ready', 'local']);

  const PLATFORM_LABELS = {
    youtube: 'YouTube',
    facebook: 'Facebook',
    instagram: 'Instagram',
  };

  const state = {
    query: '',
    platform: 'all',
    status: 'all',
    sort: 'updated_desc',
    page: 1,
    visibleLimit: PAGE_SIZE,
    errorMessage: '',
    previewDraftId: null,
    execMode: 'now',
    capabilities: {},
    selectedIds: new Set(),
    bulkDeleting: false,
  };

  function normalizeArabicWord(word) {
    return String(word || '')
      .replace(/[\u064B-\u065F\u0670\u0640]/g, '')
      .replace(/[أإآ]/g, 'ا')
      .replace(/ى/g, 'ي')
      .replace(/ة/g, 'ه');
  }

  function normalizeDialectName(dialect) {
    const raw = String(dialect || '').trim().toLowerCase();
    if (!raw) return '';
    return normalizeArabicWord(raw).replace(/\s+/g, ' ').trim();
  }

  function isEgyptianDialectAllowed(explicitDialect) {
    const norm = normalizeDialectName(explicitDialect);
    if (!norm) return false;
    return ALLOWED_EGYPTIAN_DIALECT_KEYS.has(norm);
  }

  function detectEgyptianMarkers(text) {
    const plain = String(text || '').replace(/[\u064B-\u065F\u0670\u0640]/g, '');
    const words = plain.match(/[\u0621-\u064A]+/g) || [];
    const found = [];
    const seen = new Set();
    words.forEach((word) => {
      if (MSA_EXACT_EXCLUSIONS.has(word)) return;
      const norm = normalizeArabicWord(word);
      if (EGYPTIAN_MARKERS.has(norm) && !seen.has(norm)) {
        seen.add(norm);
        found.push(word);
      }
    });
    return found;
  }

  function validateMsaText(text, explicitDialect) {
    const markers = detectEgyptianMarkers(text);
    const egyptianAllowed = isEgyptianDialectAllowed(explicitDialect);
    return {
      ok: !markers.length || egyptianAllowed,
      egyptianAllowed,
      markers,
    };
  }

  function getDraftStatus(row) {
    const wfInfo = typeof window.HTStudioWorkflow?.getDraftStatus === 'function'
      ? window.HTStudioWorkflow.getDraftStatus(row)
      : null;
    if (wfInfo?.pendingApproval) return 'pending_approval';
    if (wfInfo?.ready) return 'ready';
    const scheduledFor = row?.payload?.scheduled_for;
    if (scheduledFor && Number.isFinite(Date.parse(scheduledFor))) return 'scheduled';
    if (row?.persistence_mode !== 'supabase') return 'local';
    return 'draft';
  }

  function statusLabel(status) {
    if (status === 'pending_approval') return 'بانتظار الموافقة';
    if (status === 'ready') return 'جاهز';
    if (status === 'scheduled') return 'مجدول';
    if (status === 'local') return 'محلي فقط';
    return 'مسودة';
  }

  function computeStatusCounts(rows) {
    const counts = {
      all: rows.length,
      draft: 0,
      scheduled: 0,
      pending_approval: 0,
      ready: 0,
      local: 0,
    };
    rows.forEach((row) => {
      const st = getDraftStatus(row);
      if (Object.prototype.hasOwnProperty.call(counts, st)) counts[st] += 1;
    });
    return counts;
  }

  function formatDate(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '—';
    try {
      return d.toLocaleString('ar-JO', {
        timeZone: 'Asia/Amman',
        year: 'numeric',
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
    } catch (_) {
      return d.toLocaleString('ar');
    }
  }

  function draftExcerpt(row) {
    const p = row?.payload || {};
    const v = p.variants || {};
    const raw = String(
      p.master_text ||
      v.facebook?.message ||
      v.instagram?.caption ||
      v.youtube?.description ||
      v.youtube?.title ||
      ''
    ).trim();
    if (!raw) return 'لا يوجد نص مكتوب بعد في هذه المسودة.';
    return raw.length > 160 ? raw.slice(0, 159) + '…' : raw;
  }

  function mediaLabel(row) {
    const m = row?.payload?.media || {};
    const t = m.media_type || 'none';
    if (t === 'video') return 'فيديو مرفق';
    if (t === 'image') return 'صورة مرفقة';
    if (t === 'carousel') return 'مجموعة صور';
    return '';
  }

  function allDrafts() {
    if (!window.HTStudioDrafts || typeof window.HTStudioDrafts.list !== 'function') return [];
    const list = window.HTStudioDrafts.list();
    return Array.isArray(list) ? list : [];
  }

  function filterAndSortDrafts(rows) {
    const q = state.query.trim().toLocaleLowerCase();
    const filtered = rows.filter((row) => {
      const targets = Array.isArray(row?.payload?.target_platforms) ? row.payload.target_platforms : [];
      if (state.platform !== 'all' && !targets.includes(state.platform)) return false;

      const st = getDraftStatus(row);
      if (state.status !== 'all' && st !== state.status) return false;

      if (q) {
        const p = row?.payload || {};
        const v = p.variants || {};
        const haystack = [
          row.title,
          p.master_text,
          v.youtube?.title,
          v.youtube?.description,
          v.facebook?.message,
          v.instagram?.caption,
        ].join(' ').toLocaleLowerCase();
        if (!haystack.includes(q)) return false;
      }
      return true;
    });

    filtered.sort((a, b) => {
      const key = state.sort.startsWith('created') ? 'created_at' : 'updated_at';
      const av = String(a?.[key] || a?.updated_at || '');
      const bv = String(b?.[key] || b?.updated_at || '');
      return state.sort.endsWith('_asc') ? av.localeCompare(bv) : bv.localeCompare(av);
    });
    return filtered;
  }

  function renderKpis(rows) {
    const counts = computeStatusCounts(rows);
    const map = {
      draftsCountAll: counts.all,
      draftsCountDraft: counts.draft,
      draftsCountScheduled: counts.scheduled,
      draftsCountPendingApproval: counts.pending_approval,
      draftsCountReady: counts.ready,
      draftsCountLocal: counts.local,
    };
    Object.entries(map).forEach(([id, val]) => {
      if ($(id)) $(id).textContent = String(val);
    });
    if ($('studioDraftCount')) $('studioDraftCount').textContent = String(counts.all);

    document.querySelectorAll('[data-draft-kpi-status]').forEach((card) => {
      card.classList.toggle('is-active', card.dataset.draftKpiStatus === state.status);
    });
  }

  function resolveYoutubeChannelLabel(channelId) {
    const cid = String(channelId || '').trim();
    if (!cid) return '';
    const ytInfo = state.capabilities?.youtube || {};
    const channels = Array.isArray(ytInfo.channels) ? ytInfo.channels : [];
    const matched = channels.find(
      (ch) => String(ch.channel_id || ch.external_id || ch.id || '').trim() === cid
    );
    if (matched) {
      return String(matched.title || matched.account_name || cid);
    }
    const singleId = String(ytInfo.channel_id || ytInfo.external_id || '').trim();
    if (singleId && singleId === cid && ytInfo.account_name) {
      return String(ytInfo.account_name);
    }
    return cid;
  }

  function openPreviewModal(row) {
    const modal = $('draftPreviewModal');
    if (!modal || !row) return;
    state.previewDraftId = row.id;
    const targets = Array.isArray(row?.payload?.target_platforms) ? row.payload.target_platforms : [];
    const st = getDraftStatus(row);
    const ytChannel = resolveYoutubeChannelLabel(row?.payload?.variants?.youtube?.youtube_channel_id);
    if ($('draftPreviewTitle')) $('draftPreviewTitle').textContent = row.title || 'مسودة بدون عنوان';
    if ($('draftPreviewMeta')) {
      const parts = [
        'الحالة: ' + statusLabel(st),
        'المنصات: ' + (targets.length ? targets.map((p) => PLATFORM_LABELS[p] || p).join('، ') : 'غير محددة'),
        'آخر تحديث: ' + formatDate(row.updated_at),
      ];
      if (ytChannel) parts.push('قناة YouTube: ' + ytChannel);
      if (row?.payload?.scheduled_for) parts.push('الموعد المجدول: ' + formatDate(row.payload.scheduled_for));
      $('draftPreviewMeta').textContent = parts.join(' · ');
    }
    if ($('draftPreviewBody')) {
      const p = row.payload || {};
      const v = p.variants || {};
      $('draftPreviewBody').textContent =
        p.master_text ||
        v.facebook?.message ||
        v.instagram?.caption ||
        v.youtube?.description ||
        'لا يوجد نص في هذه المسودة.';
    }
    modal.hidden = false;
  }

  function closePreviewModal() {
    const modal = $('draftPreviewModal');
    if (modal) modal.hidden = true;
    state.previewDraftId = null;
  }

  function openDraftInStudio(id) {
    closePreviewModal();
    window.HTStudioComposer?.openDraft?.(id);
    if (window.location) window.location.hash = '#studio';
    window.HTStudioNavV2?.syncWorkspaceLinks?.(document, 'studio');
  }

  function syncBulkBar(filteredRows) {
    const bar = $('draftsBulkBar');
    const selectAll = $('draftsSelectAll');
    const delBtn = $('draftsBulkDelete');
    const list = Array.isArray(filteredRows) ? filteredRows : filterAndSortDrafts(allDrafts());
    if (bar) bar.hidden = list.length === 0;
    const selectedCount = state.selectedIds.size;
    if (selectAll) {
      selectAll.disabled = state.bulkDeleting || list.length === 0;
      selectAll.checked = list.length > 0 && list.every((row) => state.selectedIds.has(row.id));
      selectAll.indeterminate = selectedCount > 0 && !selectAll.checked;
    }
    if (delBtn) {
      delBtn.textContent = `حذف المحدد (${selectedCount})`;
      delBtn.disabled = state.bulkDeleting || selectedCount === 0;
    }
  }

  async function bulkDeleteSelected() {
    const ids = Array.from(state.selectedIds);
    if (!ids.length || state.bulkDeleting) return;
    const accepted =
      typeof window.htConfirm === 'function' &&
      (await window.htConfirm(
        `حذف ${ids.length} مسودة محددة؟ لن تُحذف سجلات الموافقات أو الوسائط المرتبطة بها.`,
        {
          title: 'تأكيد الحذف الجماعي للمسودات',
          confirmText: `حذف المحدد (${ids.length})`,
          cancelText: 'إلغاء',
          danger: true,
        },
      ));
    if (accepted !== true) return;
    state.bulkDeleting = true;
    syncBulkBar();
    let deletedCount = 0;
    let failedCount = 0;
    try {
      for (const id of ids) {
        const ok = await window.HTStudioComposer?.deleteDraftById?.(id, {
          skipConfirm: true,
          silent: true,
        });
        if (ok) {
          deletedCount += 1;
          state.selectedIds.delete(id);
        } else {
          failedCount += 1;
        }
      }
    } finally {
      state.bulkDeleting = false;
      renderDraftsScreen();
    }
    if (failedCount === 0) {
      window.htNotify?.(`تم حذف ${deletedCount} مسودة بنجاح.`, { type: 'success' });
    } else if (deletedCount > 0) {
      window.htNotify?.(`تم حذف ${deletedCount} مسودة، وتعذر حذف ${failedCount} مسودة.`, { type: 'warning' });
    } else {
      window.htNotify?.(`تعذر حذف ${failedCount} مسودة.`, { type: 'error' });
    }
  }

  function renderDraftsScreen() {
    const rows = allDrafts();
    renderKpis(rows);

    const grid = $('draftsGrid');
    const errorBox = $('draftsError');
    const metaBox = $('draftsResultsMeta');
    const pager = $('draftsPagination');
    if (!grid) return;

    if (errorBox) {
      errorBox.textContent = state.errorMessage || '';
      errorBox.hidden = !state.errorMessage;
    }

    const filtered = filterAndSortDrafts(rows);
    const visibleIdSet = new Set(filtered.map((row) => row.id));
    Array.from(state.selectedIds).forEach((id) => {
      if (!visibleIdSet.has(id)) state.selectedIds.delete(id);
    });
    const total = filtered.length;
    syncBulkBar(filtered);
    const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    if (state.page > totalPages) state.page = totalPages;

    const startIdx = (state.page - 1) * PAGE_SIZE;
    const endIdx = Math.min(total, Math.max(startIdx + PAGE_SIZE, state.visibleLimit));
    const slice = filtered.slice(startIdx, endIdx);

    if (metaBox) {
      metaBox.textContent = total
        ? `عرض ${startIdx + 1}–${Math.min(endIdx, total)} من أصل ${total} مسودة`
        : 'لا توجد مسودات مطابقة';
    }

    grid.replaceChildren();
    if (!slice.length) {
      const empty = document.createElement('div');
      empty.className = 'drafts-empty-state';
      const hasFilters = !!(state.query.trim() || state.platform !== 'all' || state.status !== 'all');
      const h3 = document.createElement('h3');
      h3.textContent = hasFilters ? 'لا توجد مسودات مطابقة للبحث أو الفلاتر' : 'لا توجد مسودات محفوظة بعد';
      const p = document.createElement('p');
      p.textContent = hasFilters
        ? 'جرّب تعديل كلمات البحث أو إعادة ضبط الفلاتر لعرض جميع المسودات.'
        : 'ابدأ بإنشاء منشور جديد في الاستوديو وسيتم حفظه هنا تلقائياً لتتمكن من تعديله أو جدولته لاحقاً.';
      const btn = document.createElement('button');
      btn.type = 'button';
      if (hasFilters) {
        btn.className = 'secondary';
        btn.textContent = 'إعادة ضبط الفلاتر';
        btn.addEventListener('click', () => {
          state.query = '';
          state.platform = 'all';
          state.status = 'all';
          state.page = 1;
          state.visibleLimit = PAGE_SIZE;
          if ($('draftsSearch')) $('draftsSearch').value = '';
          if ($('draftsPlatformFilter')) $('draftsPlatformFilter').value = 'all';
          if ($('draftsStatusFilter')) $('draftsStatusFilter').value = 'all';
          renderDraftsScreen();
        });
      } else {
        btn.textContent = 'إنشاء مسودة جديدة في الاستوديو';
        btn.addEventListener('click', () => {
          window.location.hash = '#studio';
        });
      }
      empty.append(h3, p, btn);
      grid.appendChild(empty);
      if (pager) pager.hidden = true;
      return;
    }

    slice.forEach((row) => {
      const card = document.createElement('article');
      card.className = 'draft-card';
      card.dataset.draftId = row.id;

      const st = getDraftStatus(row);
      const top = document.createElement('div');
      top.className = 'draft-card-top';
      const selectWrap = document.createElement('label');
      selectWrap.className = 'draft-card-select';
      const selectBox = document.createElement('input');
      selectBox.type = 'checkbox';
      selectBox.className = 'draft-select-checkbox';
      selectBox.checked = state.selectedIds.has(row.id);
      selectBox.disabled = state.bulkDeleting;
      selectBox.setAttribute('aria-label', 'تحديد المسودة ' + (row.title || 'بدون عنوان'));
      selectBox.addEventListener('change', () => {
        if (selectBox.checked) state.selectedIds.add(row.id);
        else state.selectedIds.delete(row.id);
        syncBulkBar(filtered);
      });
      selectWrap.appendChild(selectBox);
      const title = document.createElement('h4');
      title.className = 'draft-card-title';
      title.textContent = row.title || 'مسودة بدون عنوان';
      const badge = document.createElement('span');
      badge.className = 'draft-status-badge is-' + st;
      badge.textContent = statusLabel(st);
      top.append(selectWrap, title, badge);

      const badges = document.createElement('div');
      badges.className = 'draft-card-badges';
      const targets = Array.isArray(row?.payload?.target_platforms) ? row.payload.target_platforms : [];
      if (targets.length) {
        targets.forEach((plat) => {
          const chip = document.createElement('span');
          chip.className = 'draft-platform-chip is-' + plat;
          chip.textContent = PLATFORM_LABELS[plat] || plat;
          badges.appendChild(chip);
        });
      } else {
        const chip = document.createElement('span');
        chip.className = 'draft-platform-chip';
        chip.textContent = 'بدون منصة محددة';
        badges.appendChild(chip);
      }
      const mLabel = mediaLabel(row);
      if (mLabel) {
        const mChip = document.createElement('span');
        mChip.className = 'draft-media-chip';
        mChip.textContent = mLabel;
        badges.appendChild(mChip);
      }

      const excerpt = document.createElement('p');
      excerpt.className = 'draft-card-excerpt';
      excerpt.textContent = draftExcerpt(row);

      const dates = document.createElement('div');
      dates.className = 'draft-card-dates';
      const upd = document.createElement('span');
      upd.textContent = 'آخر تعديل: ' + formatDate(row.updated_at);
      dates.appendChild(upd);
      if (row.created_at) {
        const cr = document.createElement('span');
        cr.textContent = 'الإنشاء: ' + formatDate(row.created_at);
        dates.appendChild(cr);
      }
      if (row?.payload?.scheduled_for) {
        const sch = document.createElement('span');
        sch.textContent = 'موعد النشر: ' + formatDate(row.payload.scheduled_for);
        dates.appendChild(sch);
      }

      const actions = document.createElement('div');
      actions.className = 'draft-card-actions';

      const editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.textContent = 'تعديل';
      editBtn.addEventListener('click', () => openDraftInStudio(row.id));

      const previewBtn = document.createElement('button');
      previewBtn.type = 'button';
      previewBtn.className = 'secondary';
      previewBtn.textContent = 'معاينة';
      previewBtn.addEventListener('click', () => openPreviewModal(row));

      const dupBtn = document.createElement('button');
      dupBtn.type = 'button';
      dupBtn.className = 'secondary';
      dupBtn.textContent = 'نسخ';
      dupBtn.addEventListener('click', () => {
        try {
          window.HTStudioDrafts?.duplicate?.(row.id);
          window.HTStudioComposer?.refreshDrafts?.();
          renderDraftsScreen();
          window.htNotify?.('تم نسخ المسودة بنجاح.', { type: 'success' });
        } catch (err) {
          window.htNotify?.(err?.message || 'تعذر نسخ المسودة.', { type: 'error' });
        }
      });

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'danger';
      delBtn.textContent = 'حذف';
      delBtn.setAttribute('aria-label', 'حذف المسودة ' + (row.title || 'بدون عنوان'));
      delBtn.addEventListener('click', async () => {
        delBtn.disabled = true;
        try {
          await window.HTStudioComposer?.deleteDraftById?.(row.id);
          renderDraftsScreen();
        } finally {
          delBtn.disabled = false;
        }
      });

      actions.append(editBtn, previewBtn, dupBtn, delBtn);
      card.append(top, badges, excerpt, dates, actions);
      grid.appendChild(card);
    });

    if (pager) {
      pager.hidden = total <= PAGE_SIZE;
      const info = $('draftsPageInfo');
      if (info) info.textContent = `صفحة ${state.page} من ${totalPages}`;
      if ($('draftsPrevPage')) $('draftsPrevPage').disabled = state.page <= 1;
      if ($('draftsNextPage')) $('draftsNextPage').disabled = state.page >= totalPages;
      const loadMore = $('draftsLoadMore');
      if (loadMore) {
        loadMore.hidden = endIdx >= total;
        loadMore.textContent = `عرض المزيد (${Math.min(PAGE_SIZE, total - endIdx)}+)`;
      }
    }
  }

  /* ===== 6-Step Platform-Adaptive Studio Logic ===== */
  function selectedPlatforms() {
    return Array.from(document.querySelectorAll('input[name="studioPlatform"]:checked')).map((el) => el.value);
  }

  function populateTargetSelectors(capsData) {
    const platforms = (capsData && capsData.platforms) || {};
    state.capabilities = platforms;

    // Facebook target page selector
    const fbSelect = $('studioFacebookAccountId');
    if (fbSelect) {
      const prev = fbSelect.value;
      const fbInfo = platforms.facebook || {};
      const pages = Array.isArray(fbInfo.pages) && fbInfo.pages.length
        ? fbInfo.pages
        : (fbInfo.account_name || fbInfo.external_id)
          ? [{ id: fbInfo.external_id || fbInfo.page_id || 'default', name: fbInfo.account_name || 'صفحة Facebook المتصلة' }]
          : [];
      fbSelect.replaceChildren();
      if (!pages.length) {
        const opt = document.createElement('option');
        opt.value = '';
        opt.textContent = 'لا توجد صفحة Facebook متصلة';
        fbSelect.appendChild(opt);
      } else {
        pages.forEach((pg) => {
          const opt = document.createElement('option');
          opt.value = String(pg.id || pg.external_id || 'default');
          opt.textContent = String(pg.name || pg.account_name || 'صفحة Facebook');
          fbSelect.appendChild(opt);
        });
        if (prev && Array.from(fbSelect.options).some((o) => o.value === prev)) fbSelect.value = prev;
      }
    }

    // Instagram target account selector
    const igSelect = $('studioInstagramAccountId');
    if (igSelect) {
      const prev = igSelect.value;
      const igInfo = platforms.instagram || {};
      const accounts = Array.isArray(igInfo.accounts) && igInfo.accounts.length
        ? igInfo.accounts
        : (igInfo.account_name || igInfo.external_id)
          ? [{ id: igInfo.external_id || 'default', name: igInfo.account_name || 'حساب Instagram المتصل' }]
          : [];
      igSelect.replaceChildren();
      if (!accounts.length) {
        const opt = document.createElement('option');
        opt.value = '';
        opt.textContent = 'لا يوجد حساب Instagram متصل';
        igSelect.appendChild(opt);
      } else {
        accounts.forEach((acc) => {
          const opt = document.createElement('option');
          opt.value = String(acc.id || acc.external_id || 'default');
          opt.textContent = String(acc.name || acc.account_name || 'حساب Instagram');
          igSelect.appendChild(opt);
        });
        if (prev && Array.from(igSelect.options).some((o) => o.value === prev)) igSelect.value = prev;
      }
    }

    syncStudioAdaptiveUI();
  }

  function syncStudioAdaptiveUI() {
    const targets = selectedPlatforms();
    const hasYt = targets.includes('youtube');
    const hasFb = targets.includes('facebook');
    const hasIg = targets.includes('instagram');

    // Step 1: Target account/channel boxes shown only for selected platforms
    if ($('studioTargetYoutubeBox')) $('studioTargetYoutubeBox').hidden = !hasYt;
    if ($('studioTargetFacebookBox')) $('studioTargetFacebookBox').hidden = !hasFb;
    if ($('studioTargetInstagramBox')) $('studioTargetInstagramBox').hidden = !hasIg;

    // Step 2: Adaptive Title — required/shown dynamically only for platforms needing a title (YouTube)
    if ($('studioYoutubeTitleFieldWrap')) $('studioYoutubeTitleFieldWrap').hidden = !hasYt;
    if ($('studioTitleNotNeededNote')) $('studioTitleNotNeededNote').hidden = hasYt;
    const step2Pill = document.querySelector('.studio-step-pill[data-step="2"]');
    if (step2Pill) step2Pill.classList.toggle('is-optional', !hasYt);

    // Step 3: Show platform customization accordions relevant to selected platforms
    if ($('studioYoutubeVariant')) $('studioYoutubeVariant').hidden = targets.length > 0 && !hasYt;
    if ($('studioFacebookVariant')) $('studioFacebookVariant').hidden = targets.length > 0 && !hasFb;
    if ($('studioInstagramVariant')) $('studioInstagramVariant').hidden = targets.length > 0 && !hasIg;

    // Step 4: Show/hide remove media button
    const mediaType = $('studioMediaType')?.value || 'none';
    const hasMedia = mediaType !== 'none' || !!$('studioMediaUrl')?.value.trim();
    if ($('studioMediaClearBtn')) $('studioMediaClearBtn').hidden = !hasMedia;

    // Step 5: Live Readiness Checklist
    renderReadinessChecklist(targets, hasYt, hasMedia);

    // Step 6: Formatted schedule preview
    renderSchedulePreview();

    // Update stepper completion states
    const ytTitleVal = $('studioYoutubeTitle')?.value.trim() || '';
    const masterVal = $('studioMasterText')?.value.trim() || '';
    const anyText = !!(
      masterVal ||
      $('studioFacebookMessage')?.value.trim() ||
      $('studioInstagramCaption')?.value.trim() ||
      $('studioYoutubeDescription')?.value.trim()
    );
    const ytChannelOk = !hasYt || !($('studioYoutubeChannel')?.options.length > 1) || !!$('studioYoutubeChannel')?.value;

    const doneMap = {
      1: targets.length > 0 && ytChannelOk,
      2: !hasYt || ytTitleVal.length > 0,
      3: anyText,
      4: hasMedia || (hasFb && ($('studioFacebookType')?.value || 'text') === 'text'),
      5: targets.length > 0 && (anyText || hasMedia) && (!hasYt || ytTitleVal.length > 0),
      6: !!$('studioScheduleFor')?.value || (targets.length > 0 && (anyText || hasMedia)),
    };
    document.querySelectorAll('.studio-step-pill[data-step]').forEach((pill) => {
      const n = Number(pill.dataset.step);
      pill.classList.toggle('is-done', !!doneMap[n]);
    });

    if ($('studioStep1Status')) {
      $('studioStep1Status').textContent = targets.length ? `${targets.length} منصة مختارة` : 'مطلوب';
      $('studioStep1Status').className = 'studio-step-status ' + (targets.length ? 'is-ready' : 'is-required');
    }
    if ($('studioStep2Status')) {
      $('studioStep2Status').textContent = !hasYt ? 'غير مطلوب لهذه المنصة' : (ytTitleVal ? 'مكتمل ✓' : 'مطلوب لـ YouTube');
      $('studioStep2Status').className = 'studio-step-status ' + (!hasYt || ytTitleVal ? 'is-ready' : 'is-required');
    }
    if ($('studioStep3Status')) {
      $('studioStep3Status').textContent = anyText ? 'جاهز ✓' : 'بانتظار النص';
      $('studioStep3Status').className = 'studio-step-status ' + (anyText ? 'is-ready' : 'is-required');
    }
  }

  function renderReadinessChecklist(targets, hasYt, hasMedia) {
    const list = $('studioReadinessList');
    if (!list) return;
    list.replaceChildren();

    const items = [];
    items.push({
      level: targets.length ? 'ok' : 'error',
      text: targets.length
        ? `المنصات المستهدفة: ${targets.map((p) => PLATFORM_LABELS[p] || p).join('، ')}`
        : 'اختر منصة واحدة على الأقل في الخطوة 1.',
    });

    if (hasYt) {
      const chSel = $('studioYoutubeChannel');
      const chVal = chSel?.value || '';
      const chText = chSel?.selectedOptions?.[0]?.textContent || '';
      items.push({
        level: chVal ? 'ok' : 'warn',
        text: chVal ? `قناة YouTube المختارة: ${chText}` : 'تحقق من اختيار قناة YouTube المستهدفة (youtube_channel_id).',
      });
      const ytTitle = $('studioYoutubeTitle')?.value.trim() || '';
      items.push({
        level: ytTitle ? 'ok' : 'error',
        text: ytTitle ? 'عنوان فيديو YouTube مكتمل.' : 'عنوان فيديو YouTube مطلوب في الخطوة 2.',
      });
    }

    const mediaType = $('studioMediaType')?.value || 'none';
    if (hasYt && mediaType !== 'video') {
      items.push({ level: 'error', text: 'YouTube يتطلب إرفاق ملف فيديو في الخطوة 4.' });
    } else if (targets.includes('instagram') && mediaType === 'none') {
      items.push({ level: 'error', text: 'Instagram يتطلب صورة أو فيديو (Reel) في الخطوة 4.' });
    } else {
      items.push({
        level: hasMedia ? 'ok' : 'warn',
        text: hasMedia ? `الوسيط المرفق جاهز (${mediaType === 'video' ? 'فيديو' : 'صورة'}).` : 'منشور نصي بدون مرفقات.',
      });
    }

    const allText = [
      $('studioMasterText')?.value || '',
      $('studioYoutubeTitle')?.value || '',
      $('studioFacebookMessage')?.value || '',
      $('studioInstagramCaption')?.value || '',
    ].join(' ');
    const dialectHits = detectEgyptianMarkers(allText);
    items.push({
      level: dialectHits.length ? 'warn' : 'ok',
      text: dialectHits.length
        ? `تنبيه فصحى: رُصدت ألفاظ عامية مصرية (${dialectHits.slice(0, 4).join('، ')})`
        : 'اللغة العربية الفصحى: لا توجد مؤشرات لهجة مصرية غير مقصودة ✓',
    });

    items.forEach((entry) => {
      const li = document.createElement('li');
      li.className = 'studio-readiness-item is-' + entry.level;
      li.textContent = (entry.level === 'ok' ? '✓ ' : entry.level === 'warn' ? '⚠ ' : '✕ ') + entry.text;
      list.appendChild(li);
    });
  }

  function renderSchedulePreview() {
    const out = $('studioSchedulePreview');
    const val = $('studioScheduleFor')?.value || '';
    if (!out) return;
    if (!val) {
      out.textContent = 'لم يُحدّد موعد بعد — اختر التاريخ والوقت للجدولة.';
      return;
    }
    const d = new Date(val);
    if (Number.isNaN(d.getTime())) {
      out.textContent = 'صيغة الموعد غير صالحة.';
      return;
    }
    out.textContent = 'الموعد المختار: ' + formatDate(d.toISOString()) + ' (توقيت عمّان · Asia/Amman)';
  }

  function setExecMode(mode) {
    state.execMode = mode === 'schedule' ? 'schedule' : 'now';
    const isNow = state.execMode === 'now';
    if ($('studioExecModeNow')) $('studioExecModeNow').classList.toggle('is-active', isNow);
    if ($('studioExecModeSchedule')) $('studioExecModeSchedule').classList.toggle('is-active', !isNow);
    if ($('studioSchedulePanel')) $('studioSchedulePanel').hidden = isNow;
    const liveCard = $('htLivePublishCard');
    if (liveCard) liveCard.hidden = !isNow;
  }

  function validateSelectedMediaFile(file) {
    const box = $('studioMediaValidation');
    if (!box) return true;
    if (!file) {
      box.hidden = true;
      return true;
    }
    const allowed = {
      'image/jpeg': 'image',
      'image/png': 'image',
      'video/mp4': 'video',
      'video/quicktime': 'video',
    };
    const kind = allowed[file.type];
    const errors = [];
    if (!kind) errors.push('صيغة الملف غير مدعومة. الصيغ المسموحة: JPG وPNG وMP4 وMOV.');
    if (file.size <= 0 || file.size > 50 * 1024 * 1024) errors.push('حجم الملف يجب أن يكون أقل من 50 MB.');
    const targets = selectedPlatforms();
    if (kind === 'image' && targets.includes('youtube')) {
      errors.push('ملاحظة: YouTube يتطلب ملف فيديو ولا يقبل الصور للنشر الرئيسي.');
    }
    if (errors.length) {
      box.className = 'studio-media-validation is-error';
      box.textContent = errors.join(' ');
      box.hidden = false;
      return false;
    }
    box.className = 'studio-media-validation is-ok';
    box.textContent = `الملف «${file.name}» (${(file.size / 1048576).toFixed(2)} MB) مطابق للصيغ المدعومة وجاهز للرفع ✓`;
    box.hidden = false;
    return true;
  }

  function runMsaCheck() {
    const out = $('studioMsaStatus');
    if (!out) return;
    const text = [
      $('studioMasterText')?.value || '',
      $('studioYoutubeTitle')?.value || '',
      $('studioFacebookMessage')?.value || '',
      $('studioInstagramCaption')?.value || '',
    ].join(' ').trim();
    if (!text) {
      out.className = 'studio-msa-status is-warn';
      out.textContent = 'اكتب نص المنشور أولاً ليتم فحص سلامة العربية الفصحى.';
      out.hidden = false;
      return;
    }
    const hits = detectEgyptianMarkers(text);
    if (hits.length) {
      out.className = 'studio-msa-status is-warn';
      out.textContent = `تم رصد كلمات بلهجة مصرية (${hits.join('، ')}) — يُوصى باستبدالها بعربية فصحى واضحة وسلسة.`;
      out.hidden = false;
      return;
    }
    out.className = 'studio-msa-status is-ok';
    out.textContent = 'النص سليم بالعربية الفصحى وخالٍ من تسرب اللهجة المصرية ومناسب للقراءة والتعليق الصوتي ✓';
    out.hidden = false;
  }

  function bindEvents() {
    $('draftsSearch')?.addEventListener('input', (e) => {
      state.query = e.target.value || '';
      state.page = 1;
      state.visibleLimit = PAGE_SIZE;
      renderDraftsScreen();
    });
    $('draftsPlatformFilter')?.addEventListener('change', (e) => {
      state.platform = e.target.value || 'all';
      state.page = 1;
      state.visibleLimit = PAGE_SIZE;
      renderDraftsScreen();
    });
    $('draftsStatusFilter')?.addEventListener('change', (e) => {
      state.status = e.target.value || 'all';
      state.page = 1;
      state.visibleLimit = PAGE_SIZE;
      renderDraftsScreen();
    });
    $('draftsSort')?.addEventListener('change', (e) => {
      state.sort = e.target.value || 'updated_desc';
      state.page = 1;
      state.visibleLimit = PAGE_SIZE;
      renderDraftsScreen();
    });
    document.querySelectorAll('[data-draft-kpi-status]').forEach((card) => {
      card.addEventListener('click', () => {
        state.status = card.dataset.draftKpiStatus || 'all';
        if ($('draftsStatusFilter')) $('draftsStatusFilter').value = state.status;
        state.page = 1;
        state.visibleLimit = PAGE_SIZE;
        renderDraftsScreen();
      });
    });
    $('draftsPrevPage')?.addEventListener('click', () => {
      if (state.page > 1) {
        state.page--;
        state.visibleLimit = PAGE_SIZE;
        renderDraftsScreen();
      }
    });
    $('draftsNextPage')?.addEventListener('click', () => {
      state.page++;
      state.visibleLimit = PAGE_SIZE;
      renderDraftsScreen();
    });
    $('draftsLoadMore')?.addEventListener('click', () => {
      state.visibleLimit += PAGE_SIZE;
      renderDraftsScreen();
    });
    $('draftsSelectAll')?.addEventListener('change', (e) => {
      const filtered = filterAndSortDrafts(allDrafts());
      if (e.target.checked) {
        filtered.forEach((row) => state.selectedIds.add(row.id));
      } else {
        filtered.forEach((row) => state.selectedIds.delete(row.id));
      }
      renderDraftsScreen();
    });
    $('draftsBulkDelete')?.addEventListener('click', () => {
      bulkDeleteSelected();
    });
    $('draftsNewBtn')?.addEventListener('click', () => {
      $('studioNewDraft')?.click();
      window.location.hash = '#studio';
    });
    $('draftPreviewClose')?.addEventListener('click', closePreviewModal);
    $('draftPreviewEdit')?.addEventListener('click', () => {
      if (state.previewDraftId) openDraftInStudio(state.previewDraftId);
    });
    $('draftPreviewModal')?.addEventListener('click', (e) => {
      if (e.target === $('draftPreviewModal')) closePreviewModal();
    });

    // Studio 6-step events
    $('studioExecModeNow')?.addEventListener('click', () => setExecMode('now'));
    $('studioExecModeSchedule')?.addEventListener('click', () => setExecMode('schedule'));
    $('studioScheduleSaveBtn')?.addEventListener('click', () => {
      if (!$('studioScheduleFor')?.value) {
        window.htNotify?.('اختر تاريخاً ووقتاً للجدولة أولاً.', { type: 'warning' });
        $('studioScheduleFor')?.focus();
        return;
      }
      $('studioSaveDraft')?.click();
    });
    $('studioCheckMsaBtn')?.addEventListener('click', runMsaCheck);
    $('studioMediaFile')?.addEventListener('change', (e) => {
      validateSelectedMediaFile(e.target.files?.[0]);
    });
    $('studioMediaClearBtn')?.addEventListener('click', () => {
      window.HTStudioComposer?.clearMedia?.();
      if ($('studioMediaValidation')) $('studioMediaValidation').hidden = true;
      syncStudioAdaptiveUI();
    });
    $('studioFacebookAccountId')?.addEventListener('change', () => {
      document.dispatchEvent(new CustomEvent('htstudio:composer-change'));
    });
    $('studioInstagramAccountId')?.addEventListener('change', () => {
      document.dispatchEvent(new CustomEvent('htstudio:composer-change'));
    });

    document.querySelectorAll('.studio-step-pill[data-step]').forEach((pill) => {
      pill.addEventListener('click', () => {
        const target = $('studioStep' + pill.dataset.step);
        if (target && typeof target.scrollIntoView === 'function') {
          target.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
      });
    });

    document.addEventListener('htstudio:composer-change', syncStudioAdaptiveUI);
    document.addEventListener('htstudio:capabilities-updated', (e) => {
      populateTargetSelectors(e.detail || {});
    });
    document.addEventListener('htstudio:drafts-updated', renderDraftsScreen);
    document.addEventListener('htstudio:session-cleared', () => {
      state.errorMessage = '';
      renderDraftsScreen();
    });

    setExecMode('now');
    syncStudioAdaptiveUI();
    renderDraftsScreen();
  }

  window.HTStudioDraftsScreen = {
    render: renderDraftsScreen,
    syncStudio: syncStudioAdaptiveUI,
    setCapabilities: populateTargetSelectors,
    setError(message) {
      state.errorMessage = String(message || '');
      renderDraftsScreen();
    },
    setExecMode,
    detectEgyptianMarkers,
    isEgyptianDialectAllowed,
    validateMsaText,
    getDraftStatus,
    statusLabel,
    computeStatusCounts,
    EGYPTIAN_MARKERS,
    MSA_EXACT_EXCLUSIONS,
    ALLOWED_EGYPTIAN_DIALECT_KEYS,
    SUPPORTED_STATUSES,
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bindEvents);
  } else {
    bindEvents();
  }
})();
