/**
 * portfolio.js — Site içeriği.
 *
 * İçerik burada DEĞİL, backend/data/knowledge.json'da düzenlenir (klonla ortak tek kaynak).
 * content.generated.json ondan üretilir (bkz. scripts/build-content.mjs).
 */
import content from './content.generated.json';

export const { about, experience, skills, certifications, projects, social } = content;

/** language === 'en' ise obj[key + '_en'] döner (varsa), yoksa obj[key] */
export function pick(obj, key, lang) {
  const enVal = obj[`${key}_en`];
  return (lang === 'en' && enVal != null) ? enVal : obj[key];
}
