/**
 * build-content.mjs — Site içeriğini klonun bilgi kaynağından üretir.
 *
 * backend/data/knowledge.json tek doğruluk kaynağıdır: klon da site de ondan beslenir. Bu betik
 * yalnız sitede görünen alanları src/data/content.generated.json dosyasına yazar; `npm run dev`
 * ve `npm run build` öncesinde kendiliğinden çalışır. Üretilen dosyayı elle düzenleme.
 *
 * Vercel gibi yalnız frontend/ klasörünü gören ortamlarda kaynak bulunmaz; depodaki son üretilmiş
 * dosya kullanılır. Bu yüzden üretilen dosya da commit edilir.
 */
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const SOURCE = fileURLToPath(new URL('../../backend/data/knowledge.json', import.meta.url));
const TARGET = fileURLToPath(new URL('../src/data/content.generated.json', import.meta.url));

const MONTHS = {
  tr: ['Oca', 'Şub', 'Mar', 'Nis', 'May', 'Haz', 'Tem', 'Ağu', 'Eyl', 'Eki', 'Kas', 'Ara'],
  en: ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'],
};
const ONGOING = { tr: 'Devam', en: 'Present' };

function month(value, lang) {
  const [year, m] = value.split('-');
  return `${MONTHS[lang][Number(m) - 1]} ${year}`;
}

/** start/end + yer → "Tem 2026 — Eyl 2026 · Balıkesir" */
function period(e, lang) {
  const end = e.end ? month(e.end, lang) : ONGOING[lang];
  const place = (lang === 'en' && e.location_en) || e.location;
  return `${month(e.start, lang)} — ${end}${place ? ` · ${place}` : ''}`;
}

function buildContent(kb) {
  const { years_of_experience: years, ...about } = kb.site.about;
  return {
    about: {
      name: kb.name,
      ...about,
      email: kb.contact.email,
      highlights: [
        { value: years, suffix: '+', label: 'Yıl Deneyim', label_en: 'Years of Experience' },
        { value: kb.projects.length, suffix: '', label: 'Proje', label_en: 'Projects' },
        { value: kb.certifications.length, suffix: '', label: 'Sertifika', label_en: 'Certifications' },
      ],
      education: kb.education.map((e) => ({ school: e.school, ...e.site })),
    },
    experience: kb.experience.map((e) => ({
      ...e.site,
      date: period(e, 'tr'),
      date_en: period(e, 'en'),
      current: !e.end,
    })),
    skills: kb.site.skills,
    certifications: kb.certifications
      .filter((c) => c.site !== false)
      .map(({ name, name_en, issuer, image }) => ({ name, name_en, issuer, image })),
    projects: kb.projects.map((p) => ({
      name: p.name,
      github: p.github ?? '',
      demo: p.url ?? '',
      download: p.download ?? '',
      ...p.site,
    })),
    social: {
      github: kb.contact.github,
      linkedin: kb.contact.linkedin,
      medium: kb.contact.medium,
      email: kb.contact.email,
    },
  };
}

if (existsSync(SOURCE)) {
  const content = buildContent(JSON.parse(readFileSync(SOURCE, 'utf8')));
  writeFileSync(TARGET, `${JSON.stringify(content, null, 2)}\n`);
  console.log(`İçerik üretildi: ${content.projects.length} proje, ${content.experience.length} deneyim`);
} else if (existsSync(TARGET)) {
  console.log('knowledge.json bulunamadı, depodaki content.generated.json kullanılıyor');
} else {
  throw new Error(`Ne ${SOURCE} ne de ${TARGET} var`);
}
