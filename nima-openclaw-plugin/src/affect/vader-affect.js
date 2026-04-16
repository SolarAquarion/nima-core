/**
 * VADER-inspired Affect Analyzer for Panksepp's 7 Primary Affects
 * ================================================================
 * Deterministic, consistent, packageable. No API calls.
 * 
 * Based on VADER (Valence Aware Dictionary and sEntiment Reasoner)
 * adapted for Panksepp's 7-affect model instead of pos/neg/neutral.
 * 
 * Features:
 *   - 450+ word lexicon with affect weights
 *   - Caps amplification (1.5x)
 *   - Punctuation intensity (!!! = boost)
 *   - Negation handling ("not happy" → invert valence)  
 *   - Degree modifiers ("very", "extremely", "so" → scale)
 *   - Emoji mapping (40+ emoji → affects)
 *   - Conjunction pivot ("but" → weight latter clause)
 *   - Deterministic: same input = same output always
 */

import { LEXICON, EMOJI_AFFECTS } from "./emotion-lexicon.js";

// Degree modifiers scale affect intensity
const DEGREE_MODIFIERS = {
  // Boosters
  "very": 1.5, "extremely": 1.8, "incredibly": 1.7, "really": 1.4,
  "so": 1.4, "absolutely": 1.7, "totally": 1.5, "completely": 1.6,
  "utterly": 1.7, "super": 1.5, "damn": 1.5, "freaking": 1.5,
  "fucking": 1.8, "insanely": 1.7, "ridiculously": 1.5,
  // Dampeners  
  "barely": 0.4, "hardly": 0.4, "slightly": 0.5, "somewhat": 0.6,
  "kind of": 0.5, "kinda": 0.5, "a bit": 0.6, "a little": 0.5,
  "sort of": 0.5, "mildly": 0.5,
};

// Negation words flip valence
const NEGATION_WORDS = new Set([
  "not", "no", "never", "neither", "nobody", "nothing", "nowhere",
  "nor", "cannot", "cant", "can't", "don't", "dont", "doesn't", "doesnt",
  "didn't", "didnt", "won't", "wont", "wouldn't", "wouldnt",
  "shouldn't", "shouldnt", "isn't", "isnt", "aren't", "arent",
  "wasn't", "wasnt", "weren't", "werent", "hasn't", "hasnt",
  "haven't", "havent", "hadn't", "hadnt",
]);

// Conjunction pivots — "but" shifts weight to second clause
const PIVOT_WORDS = new Set(["but", "however", "although", "yet", "nevertheless"]);


// Build lowercase lookup from the shared emotion lexicon
const LEXICON_LOWER = {};
for (const [word, affects] of Object.entries(LEXICON)) {
  LEXICON_LOWER[word.toLowerCase()] = affects;
}

const AFFECTS = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"];

/**
 * Analyze text and return Panksepp affect scores.
 * Deterministic: same input always produces same output.
 * 
 * @param {string} text - Input text to analyze
 * @returns {{ affects: Object<string, number>, intensity: number, matchCount: number, debug: Object }}
 */
export function analyzeAffect(text) {
  if (!text || typeof text !== "string" || text.length < 2) {
    return { affects: {}, intensity: 0, matchCount: 0, debug: { reason: "empty" } };
  }
  
  const affects = {};
  const matchedWords = [];
  
  // === STEP 1: Emoji detection (before text processing) ===
  for (const [emoji, mapping] of Object.entries(EMOJI_AFFECTS)) {
    const count = (text.split(emoji).length - 1);
    if (count > 0) {
      matchedWords.push({ word: emoji, type: "emoji" });
      for (const [affect, weight] of Object.entries(mapping)) {
        affects[affect] = (affects[affect] || 0) + weight * Math.min(count, 3);
      }
    }
  }
  
  // === Pre-compute text signals ===
  const capsRatio = text.replace(/[^a-zA-Z]/g, "").length > 0
    ? (text.replace(/[^A-Z]/g, "").length / text.replace(/[^a-zA-Z]/g, "").length)
    : 0;
  const capsBoost = capsRatio > 0.5 && text.length > 3 ? 1.5 : 1.0;
  const exclamations = (text.match(/!/g) || []).length;
  const punctBoost = 1.0 + Math.min(exclamations, 5) * 0.1;
  
  // === STEP 1b: Idiom/phrase detection ===
  const lower = text.toLowerCase();
  const IDIOMS = {
    "had it": { RAGE: 0.8 },
    "had enough": { RAGE: 0.7 },
    "fed up": { RAGE: 0.7 },
    "sick of": { RAGE: 0.6 },
    "tired of": { RAGE: 0.5 },
    "can't stand": { RAGE: 0.7 },
    "drives me crazy": { RAGE: 0.7 },
    "driving me crazy": { RAGE: 0.7 },
    "drive me crazy": { RAGE: 0.7 },
    "piss me off": { RAGE: 0.8 },
    "pisses me off": { RAGE: 0.8 },
    "pissing me off": { RAGE: 0.8 },
    "makes me angry": { RAGE: 0.7 },
    "going crazy": { RAGE: 0.5, PANIC: 0.4 },
    "losing my mind": { RAGE: 0.5, PANIC: 0.5 },
    "at my limit": { RAGE: 0.6, PANIC: 0.3 },
    "breaking point": { RAGE: 0.7, PANIC: 0.4 },
    "over it": { RAGE: 0.5 },
    "done with": { RAGE: 0.5 },
    "give up": { PANIC: 0.6, RAGE: 0.3 },
    "no way": { RAGE: 0.4, FEAR: 0.2 },
    "what the hell": { RAGE: 0.6 },
    "what the heck": { RAGE: 0.4 },
    "oh my god": { FEAR: 0.3, SEEKING: 0.3 },
    "i love": { CARE: 0.9 },
    "thank you": { CARE: 0.6, PLAY: 0.2 },
    "so excited": { SEEKING: 0.8, PLAY: 0.5 },
    "can't wait": { SEEKING: 0.7, PLAY: 0.4 },
    "hell yeah": { PLAY: 0.7, SEEKING: 0.3 },
    "let's go": { SEEKING: 0.6, PLAY: 0.4 },
  };
  
  for (const [phrase, mapping] of Object.entries(IDIOMS)) {
    if (lower.includes(phrase)) {
      matchedWords.push({ word: phrase, type: "idiom" });
      for (const [affect, weight] of Object.entries(mapping)) {
        affects[affect] = (affects[affect] || 0) + weight * (capsBoost > 1 ? capsBoost : 1);
      }
    }
  }
  
  // === STEP 2: Tokenize and word-level analysis ===
  const rawWords = text.toLowerCase().replace(/['']/g, "'").split(/[\s,.:;()\[\]{}"]+/).filter(Boolean);
  
  // Remove exclamation/question from tokens
  const words = rawWords.map(w => w.replace(/[!?]+$/, "")).filter(Boolean);
  
  // === STEP 3: Word-by-word analysis with context ===
  let negationActive = false;
  let negationWindow = 0;  // Track remaining words that negation applies to
  let degreeModifier = 1.0;
  let pivotSeen = false;
  const prePhrase = [];
  const postPhrase = [];
  
  for (let i = 0; i < words.length; i++) {
    const word = words[i];
    
    // Check for pivot words ("but")
    if (PIVOT_WORDS.has(word)) {
      pivotSeen = true;
      negationActive = false;
      negationWindow = 0;
      degreeModifier = 1.0;
      continue;
    }
    
    // Check for negation - set 2-word window
    if (NEGATION_WORDS.has(word)) {
      negationActive = true;
      negationWindow = 2;  // Negate next 2 words
      continue;
    }
    
    // Check for degree modifiers
    if (DEGREE_MODIFIERS[word]) {
      degreeModifier = DEGREE_MODIFIERS[word];
      continue;
    }
    
    // Check two-word degree modifiers
    if (i < words.length - 1) {
      const twoWord = word + " " + words[i + 1];
      if (DEGREE_MODIFIERS[twoWord]) {
        degreeModifier = DEGREE_MODIFIERS[twoWord];
        continue;
      }
    }
    
    // Stem and lookup
    const stems = [word];
    if (word.endsWith("ing") && word.length > 5) stems.push(word.slice(0, -3));
    if (word.endsWith("ed") && word.length > 4) stems.push(word.slice(0, -2));
    if (word.endsWith("ly") && word.length > 4) stems.push(word.slice(0, -2));
    if (word.endsWith("ness") && word.length > 6) stems.push(word.slice(0, -4));
    if (word.endsWith("ful") && word.length > 5) stems.push(word.slice(0, -3));
    if (word.endsWith("less") && word.length > 6) stems.push(word.slice(0, -4));
    if (word.endsWith("s") && word.length > 3 && !word.endsWith("ss")) stems.push(word.slice(0, -1));
    
    for (const stem of stems) {
      const mapping = LEXICON_LOWER[stem];
      if (mapping) {
        matchedWords.push({ word, stem, type: "lexicon" });
        
        // Check if this word was ALL CAPS in original
        const origWord = text.split(/[\s,.:;!?()\[\]{}"]+/).find(w => w.toLowerCase() === word);
        const wordCapsBoost = origWord && origWord === origWord.toUpperCase() && origWord.length > 2 ? 1.5 : 1.0;
        
        const effectiveModifier = degreeModifier * wordCapsBoost * capsBoost * punctBoost;
        
        for (const [affect, weight] of Object.entries(mapping)) {
          let effectiveWeight = weight * effectiveModifier;
          
          // Negation inverts the affect
          if (negationActive) {
            // "not happy" → reduce PLAY, increase slight PANIC
            effectiveWeight *= -0.5;
          }
          
          const bucket = pivotSeen ? postPhrase : prePhrase;
          bucket.push({ affect, weight: effectiveWeight });
        }
        
        // Reset modifiers after use, but keep negation window count
        if (negationWindow > 0) negationWindow--;
        if (negationWindow === 0) negationActive = false;
        degreeModifier = 1.0;
        break;
      }
    }
    
    // Reset negation window when no word match occurred (2 words passed)
    if (negationActive && negationWindow > 0) negationWindow--;
    if (negationWindow === 0) negationActive = false;
  }
  
  // === STEP 4: Combine pre/post pivot phrases ===
  // "but" gives 70% weight to post-phrase, 30% to pre-phrase
  const preWeight = pivotSeen ? 0.3 : 1.0;
  const postWeight = pivotSeen ? 0.7 : 0.0;
  
  for (const { affect, weight } of prePhrase) {
    affects[affect] = (affects[affect] || 0) + weight * preWeight;
  }
  for (const { affect, weight } of postPhrase) {
    affects[affect] = (affects[affect] || 0) + weight * postWeight;
  }
  
  // === STEP 5: Normalize ===
  // Clamp negative values (from negation) to 0
  for (const affect of AFFECTS) {
    if (affects[affect] !== undefined) {
      affects[affect] = Math.max(0, affects[affect]);
    }
  }
  
  // Scale: don't divide by sqrt(matchCount) — that was the old bug.
  // Instead, normalize so max affect is ≤ 1.0
  const maxAffect = Math.max(...Object.values(affects), 0.001);
  if (maxAffect > 1.0) {
    for (const affect of AFFECTS) {
      if (affects[affect]) affects[affect] /= maxAffect;
    }
  }
  
  // Overall intensity based on match density and modifiers
  const wordCount = words.length || 1;
  const matchDensity = matchedWords.length / wordCount;
  const intensity = Math.min(1.0, matchDensity * capsBoost * punctBoost);
  
  return {
    affects,
    intensity: Math.max(0.3, intensity), // minimum 0.3 intensity for any matched content
    matchCount: matchedWords.length,
    debug: {
      matchedWords: matchedWords.map(m => m.word),
      capsBoost,
      punctBoost,
      pivotSeen,
      matchDensity: Math.round(matchDensity * 100) / 100,
    },
  };
}