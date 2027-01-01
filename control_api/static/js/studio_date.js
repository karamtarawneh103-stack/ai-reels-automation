(() => {
  'use strict';

  const AMMAN_OFFSET_MS = 3 * 60 * 60 * 1000;
  const LRI = '\u2066';
  const RLI = '\u2067';
  const PDI = '\u2069';
  const EMPTY = '—';
  const LOCAL_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/;
  const SLOT_RE = /^(\d{2}):(\d{2})$/;

  function pad2(n) {
    return String(n).padStart(2, '0');
  }

  function toValidDate(value) {
    if (value === null || value === undefined || value === '') return null;
    if (value instanceof Date) {
      return Number.isNaN(value.getTime()) ? null : value;
    }
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }

  function toAmmanParts(value) {
    const d = toValidDate(value);
    if (!d) return null;
    const shifted = new Date(d.getTime() + AMMAN_OFFSET_MS);
    return {
      year: shifted.getUTCFullYear(),
      month: shifted.getUTCMonth() + 1,
      day: shifted.getUTCDate(),
      hour24: shifted.getUTCHours(),
      minute: shifted.getUTCMinutes(),
      second: shifted.getUTCSeconds(),
    };
  }

  function formatHourMinute(hour24, minute) {
    const period = hour24 >= 12 ? 'م' : 'ص';
    const hour12 = hour24 % 12 || 12;
    return `${hour12}:${pad2(minute)} ${period}`;
  }

  function formatDate(value) {
    const p = toAmmanParts(value);
    if (!p) return EMPTY;
    return `${LRI}${pad2(p.day)}/${pad2(p.month)}/${String(p.year).padStart(4, '0')}${PDI}`;
  }

  function formatTime(value) {
    const p = toAmmanParts(value);
    if (!p) return EMPTY;
    return `${RLI}${formatHourMinute(p.hour24, p.minute)}${PDI}`;
  }

  function format(value) {
    const p = toAmmanParts(value);
    if (!p) return EMPTY;
    const datePart = `${pad2(p.day)}/${pad2(p.month)}/${String(p.year).padStart(4, '0')}`;
    const timePart = formatHourMinute(p.hour24, p.minute);
    return `${LRI}${datePart}${PDI} · ${RLI}${timePart}${PDI}`;
  }

  function formatSlotTime(hhmm) {
    const match = SLOT_RE.exec(String(hhmm || '').trim());
    if (!match) return EMPTY;
    const hour24 = Number(match[1]);
    const minute = Number(match[2]);
    if (hour24 > 23 || minute > 59) return EMPTY;
    return `${RLI}${formatHourMinute(hour24, minute)}${PDI}`;
  }

  function ammanLocalToIso(localValue) {
    const match = LOCAL_RE.exec(String(localValue || '').trim());
    if (!match) return null;
    const year = Number(match[1]);
    const month = Number(match[2]);
    const day = Number(match[3]);
    const hour = Number(match[4]);
    const minute = Number(match[5]);
    const second = match[6] ? Number(match[6]) : 0;
    if (month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || minute > 59 || second > 59) {
      return null;
    }
    const utcCheck = new Date(Date.UTC(year, month - 1, day, hour, minute, second));
    if (utcCheck.getUTCFullYear() !== year || utcCheck.getUTCMonth() + 1 !== month || utcCheck.getUTCDate() !== day) {
      return null;
    }
    return new Date(utcCheck.getTime() - AMMAN_OFFSET_MS).toISOString();
  }

  function isoToAmmanLocal(isoValue) {
    const p = toAmmanParts(isoValue);
    if (!p) return '';
    return `${String(p.year).padStart(4, '0')}-${pad2(p.month)}-${pad2(p.day)}T${pad2(p.hour24)}:${pad2(p.minute)}`;
  }

  function nowAmmanParts(nowMs = Date.now()) {
    return toAmmanParts(nowMs);
  }

  window.HTStudioDate = {
    TIMEZONE: 'Asia/Amman',
    OFFSET_MINUTES: 180,
    format,
    formatDate,
    formatTime,
    formatSlotTime,
    ammanLocalToIso,
    isoToAmmanLocal,
    nowAmmanParts,
  };
})();
