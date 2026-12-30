// ─── Answer options (shared across all categories) ──────────────────────────
export const ANSWER_OPTIONS = [
  { value: 'A', label: 'Rarely or Never', score: 1 },
  { value: 'B', label: 'Sometimes',       score: 2 },
  { value: 'C', label: 'Often',           score: 3 },
  { value: 'D', label: 'Almost Always',   score: 4 },
]

// Kannada labels for the answer options — used only on the career-fit
// questionnaire (counselling-10th / counselling-12th), which supports an
// English/Kannada toggle. Values/scores are identical to ANSWER_OPTIONS;
// this only swaps the display label.
export const ANSWER_OPTIONS_KN = [
  { value: 'A', label: 'ಅಪರೂಪವಾಗಿ ಅಥವಾ ಎಂದಿಗೂ ಇಲ್ಲ', score: 1 },
  { value: 'B', label: 'ಕೆಲವೊಮ್ಮೆ',                     score: 2 },
  { value: 'C', label: 'ಆಗಾಗ್ಗೆ',                       score: 3 },
  { value: 'D', label: 'ಬಹುತೇಕ ಯಾವಾಗಲೂ',                score: 4 },
]

// ─── Category definitions ─────────────────────────────────────────────────────
export const CATEGORIES = [
  {
    id: 'student',
    label: 'Children and Students',
    ageRange: '10 – 16 years',
    icon: '📚',
    description: 'For school-going students aged 10 to 16',
    color: 'from-blue-500 to-blue-600',
    bg: 'bg-blue-50',
    border: 'border-blue-200',
  },
  {
    id: 'young-adult',
    label: 'Youngsters and Gen Z',
    ageRange: '17 – 25 years',
    icon: '🎓',
    description: 'For college students and young adults aged 17 to 25',
    color: 'from-indigo-500 to-indigo-600',
    bg: 'bg-indigo-50',
    border: 'border-indigo-200',
  },
  {
    id: 'married',
    label: 'Adult & Couples',
    ageRange: '26 – 55 years',
    icon: '💍',
    description: 'For adults and couples assessing individual and relationship wellbeing',
    color: 'from-rose-500 to-rose-600',
    bg: 'bg-rose-50',
    border: 'border-rose-200',
  },
  {
    id: 'divorced',
    label: 'Working Professionals',
    ageRange: '22 – 55 years',
    icon: '💼',
    description: 'For working professionals managing career stress and work-life balance',
    color: 'from-emerald-500 to-emerald-600',
    bg: 'bg-emerald-50',
    border: 'border-emerald-200',
  },
  {
    id: 'older',
    label: 'Senior Citizens',
    ageRange: '55+ years',
    icon: '🌟',
    description: 'For older adults aged 55 and above',
    color: 'from-purple-500 to-purple-600',
    bg: 'bg-purple-50',
    border: 'border-purple-200',
  },
  {
    id: 'single-mother',
    label: 'Single Parents',
    ageRange: '21 – 55 years',
    icon: '🤝',
    description: 'For single parents navigating the unique challenges of solo parenting',
    color: 'from-pink-500 to-pink-600',
    bg: 'bg-pink-50',
    border: 'border-pink-200',
  },
  {
    id: 'counselling-10th',
    label: 'Counselling for 10th',
    ageRange: '15 – 16 years',
    icon: '📖',
    description: 'Career aptitude and interest assessment for 10th standard students',
    color: 'from-orange-500 to-orange-600',
    bg: 'bg-orange-50',
    border: 'border-orange-200',
  },
  {
    id: 'counselling-12th',
    label: 'Counselling for 12th',
    ageRange: '17 – 18 years',
    icon: '🏫',
    description: 'Career direction and college readiness assessment for 12th standard students',
    color: 'from-cyan-500 to-cyan-600',
    bg: 'bg-cyan-50',
    border: 'border-cyan-200',
  },
]

// ─── Questions ────────────────────────────────────────────────────────────────
// Questions are NOT stored in the code. They come from each category's PDF
// (question-pdfs/ in the repo, or the PDF an admin uploads in Admin →
// Questions) and are served by the API: GET /api/questions/<category>.

// ─── Scoring ──────────────────────────────────────────────────────────────────
/**
 * @param {Record<number, string>} answers  - { questionId: 'A' | 'B' | 'C' | 'D' }
 * @param {string} categoryId
 * @returns {{ score: number, total: number, safetyFlag: boolean, level: string, label: string, action: string, color: string }}
 */
// questions param allows DB-loaded questions to be passed in; falls back to static
export function calculateResult(answers, categoryId, questions) {
  const optionScore = { A: 1, B: 2, C: 3, D: 4 }

  let score = 0
  let safetyFlag = false
  let lowCount = 0  // A or B
  let highCount = 0 // C or D

  questions.forEach((q) => {
    const answer = answers[q.id]
    if (!answer) return

    if (q.safetyQuestion && (answer === 'C' || answer === 'D')) safetyFlag = true

    // Numeric score (for display bar)
    const raw = optionScore[answer]
    score += q.reversed ? 5 - raw : raw

    // PDF pattern count (raw answer, not reversed)
    if (answer === 'A' || answer === 'B') lowCount++
    else highCount++
  })

  const total = questions.length
  const answered = lowCount + highCount
  const highRatio = answered > 0 ? highCount / answered : 0
  const lowRatio  = answered > 0 ? lowCount  / answered : 0

  // Classification follows the PDF scoring guide:
  // Mostly A's & B's (≥60% low) → Healthy Coping
  // Mostly C's & D's (≥60% high) → High Distress
  // Everything in between → Moderate Stress
  let level, label, action, color

  if (lowRatio >= 0.6) {
    level  = 'healthy'
    label  = 'Healthy Coping'
    color  = 'green'
    action = "You appear to be managing well. Continue encouraging open communication, healthy habits, and self-care. Remember it's always okay to talk to someone if things change."
  } else if (highRatio >= 0.6) {
    level  = 'high'
    label  = 'High Distress'
    color  = 'red'
    action = 'Your responses suggest you may be experiencing significant mental health challenges. We strongly encourage you to reach out to a counsellor, therapist, or trusted healthcare professional for a proper evaluation and support.'
  } else {
    level  = 'moderate'
    label  = 'Moderate Stress'
    color  = 'yellow'
    action = 'You may be feeling overwhelmed in certain areas of your life. Consider talking to a trusted person, introducing stress-relief activities, and paying attention to how you feel day to day.'
  }

  return { score, total, safetyFlag, level, label, action, color }
}

// ─── Career-fit scoring (10th/12th counselling) ───────────────────────────────
// Follows the PDF's "Scoring & Assessment Guide": the Part with the highest
// concentration of C/D answers indicates the student's dominant aptitude profile.
const CAREER_PROFILES_10TH = {
  1: { title: 'The Analytical / Scientific Mind', color: '#22c55e',
       action: 'Recommended Stream: Science (PCM/PCB). Explore Careers In: Engineering, Data Science, Medicine, Research, Architecture.' },
  2: { title: 'The Creative / Expressive Mind', color: '#e879f9',
       action: 'Recommended Stream: Arts & Humanities. Explore Careers In: Design, Journalism, Literature, Fine Arts, Media, Law.' },
  3: { title: 'The Enterprising / Leadership Mind', color: '#f59e0b',
       action: 'Recommended Stream: Commerce / Business. Explore Careers In: Management, Finance, Entrepreneurship, Marketing, Corporate Law.' },
  4: { title: 'The Empathetic / Social Mind', color: '#0d9488',
       action: 'Recommended Stream: Humanities or Science (PCB). Explore Careers In: Psychology, Healthcare, Teaching, Social Work, Public Policy.' },
  5: { title: 'The Practical / Technical Mind', color: '#3b82f6',
       action: 'Recommended Stream: Science (Computer Science) or Vocational/Diploma Tracks. Explore Careers In: IT/Software, Robotics, Applied Engineering, Digital Media, Skilled Trades.' },
  multipotentialite: { title: 'The Multipotentialite', color: '#a855f7',
       action: 'Recommended Action: Focus on interdisciplinary combinations (e.g., Commerce with Math, Arts with Economics). Encourage shadowing professionals to narrow down practical interests.' },
}

const CAREER_PROFILES_12TH = {
  1: { title: 'The Deep Tech / Analytical Mind', color: '#22c55e',
       action: 'Target Degrees: B.Tech / B.E. (Computer Science, Mechanical, AI), B.Sc. (Physics, Mathematics, Data Science). Action: Focus on entrance exams (JEE, etc.) and build a portfolio of coding or hardware projects.' },
  2: { title: 'The Creative / Design Mind', color: '#e879f9',
       action: 'Target Degrees: B.Arch, B.Des (UI/UX, Product Design), B.A. (Journalism, Mass Comm, Fine Arts). Action: Begin compiling a strong visual portfolio or writing samples. Look into design entrance exams (NID, NIFT, NATA).' },
  3: { title: 'The Enterprise / Strategic Mind', color: '#f59e0b',
       action: 'Target Degrees: BBA, B.Com (Hons), CA / CS / CFA tracks, Integrated Law (BBA LLB). Action: Participate in business case competitions. Research management entrance exams (IPMAT, CUET) or CA foundational courses.' },
  4: { title: 'The Health / Society Mind', color: '#0d9488',
       action: 'Target Degrees: MBBS, BDS, B.Sc. (Psychology, Nursing), B.A. (Political Science, Sociology), BA LLB. Action: Prepare for medical entrances (NEET) or law entrances (CLAT). Consider volunteering with NGOs to build a social work profile.' },
  5: { title: 'The Applied / Operational Mind', color: '#3b82f6',
       action: 'Target Degrees/Certifications: B.Sc. (Hospitality / Hotel Management), Commercial Pilot Training, Culinary Arts, Supply Chain Diplomas. Action: Research specialized training academies rather than traditional universities. Look for immediate internships in the hospitality or operations sector.' },
}

/**
 * Scores the 10th/12th career counselling assessments using the PDF's dominant-part
 * rubric, instead of the mental-health "Healthy Coping / Distress" scale used by calculateResult.
 * @param {Record<number, string>} answers - { questionId: 'A' | 'B' | 'C' | 'D' }
 * @param {string} categoryId - 'counselling-10th' | 'counselling-12th'
 * @returns {{ score: number, total: number, safetyFlag: boolean, level: string, label: string, action: string, color: string }}
 */
export function calculateCareerFitResult(answers, categoryId, questions) {
  const optionScore = { A: 1, B: 2, C: 3, D: 4 }
  const partHits = { 1: 0, 2: 0, 3: 0, 4: 0, 5: 0 }
  let score = 0

  questions.forEach((q) => {
    const answer = answers[q.id]
    if (!answer) return

    score += optionScore[answer]

    const partNum = Number(q.part.match(/Part (\d)/)?.[1])
    if (partNum && (answer === 'C' || answer === 'D')) partHits[partNum]++
  })

  const total = questions.length
  const profiles = categoryId === 'counselling-12th' ? CAREER_PROFILES_12TH : CAREER_PROFILES_10TH

  const maxHits = Math.max(...Object.values(partHits))
  const topParts = Object.keys(partHits).filter((n) => partHits[n] === maxHits)

  // Only the 10th-grade guide defines a "Multipotentialite" fallback for an even spread.
  const profile = categoryId !== 'counselling-12th' && topParts.length > 1
    ? profiles.multipotentialite
    : profiles[topParts[0]]

  return {
    score,
    total,
    safetyFlag: false,
    level: 'career',
    label: profile.title,
    action: profile.action,
    color: profile.color,
  }
}
