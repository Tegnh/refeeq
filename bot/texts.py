"""كل النصوص العربية للبوت في مكان واحد.

النبرة: صديق مباشر يتابعك، بدون حماس مبالغ ولا رسمية زائدة.
"""

# ---------- أزرار ----------

BTN_STARTED = "بدأت ✅"
BTN_SKIP = "ما قدرت اليوم"

BTN_REASON_TIRED = "تعبان"
BTN_REASON_BUSY = "مشغول"
BTN_REASON_HARD = "صعب"

BTN_DEFER = "أجّل"
BTN_CONFIRM_YES = "نعم"
BTN_CONFIRM_NO = "لا"

BTN_COURSE_APPROVE = "اعتمد الخطة ✅"
BTN_COURSE_EDIT = "عدّل"
BTN_COURSE_CANCEL = "ألغِ"

BTN_CHECKIN_PLUS1 = "+1"
BTN_CHECKIN_PLUS5 = "+5"
BTN_CHECKIN_NONE = "ما تقدّمت"

BTN_COURSE_CONTINUE = "نكمله"
BTN_COURSE_REDUCE = "نقلّص الوتيرة"
BTN_COURSE_CLOSE = "نغلقه"

# ---------- أوامر ----------

START = (
    "هلا، أنا رفيق.\n"
    "شغلتي بسيطة: كل يوم الساعة {reminder_time} أرسل لك درسك، وأنت تقول لي وش صار.\n"
    "\n"
    "الأوامر:\n"
    "/today — أرسل لك درس اليوم الآن\n"
    "/stats — ملخص تقدمك\n"
    "/insights — نظرة على نمطك (أوقات ردّك، أكثر يوم تتخطى فيه)\n"
    "/pause 3 — وقّف التذكير 3 أيام مثلاً\n"
    "/goals — شجرة أهدافك (سنوي/ربعي/شهري) مع نسبة كل واحد\n"
    "/dashboard — بطاقة سريعة: الكورس، الستريك، أقرب أحداثك، وأهدافك الربعية\n"
    "\n"
    "وتقدر تكلمني عادي بكلامك: \"أجّل التذكير الساعة 8\"، \"عندي دورة الأربعاء الساعة "
    "7 مساءً\"، \"هدفي الربعي أخلّص كورس رياضيات\"، وأفهم عليك."
)

DAILY_LESSON = (
    "درس اليوم:\n"
    "\n"
    "الدرس {lesson_no}: {title}\n"
    "المدة: {minutes} دقيقة تقريباً\n"
    "{extra}"
    "\n"
    "🔥 الستريك: {streak}"
)
LESSON_LINK_LINE = "الرابط: {url}\n"
LESSON_CONCEPT_LINE = "الفكرة: {concept}\n"

STARTED_OK = "تمام، سجّلتها. افتح الرابط وخذ راحتك في الدرس. بعد ما تخلص وقت الدرس بأسألك سؤال بسيط أتأكد فيه إنك فاهم."

SKIP_ASK_REASON = "ولا يهمك. بس علّمني، وش المانع؟"

SKIP_REPLIES = {
    "tired": "أفهمك. ارتح اليوم، وبكرة نكمل من نفس المكان.",
    "busy": "يصير. الدرس ما يروح، بكرة أذكّرك فيه.",
    "hard": "طبيعي تحس كذا أحياناً. بكرة جرّب تقسمه على جلستين.",
}

# ---------- يوم النجاة ----------

SURVIVAL_OFFER = (
    "بس لا يروح يومك فاضي — سؤال سريع من درس فات (دقيقتين بس)، "
    "جاوب عليه وأحافظ لك على الستريك:\n\n{question}"
)
SURVIVAL_THANKS = "تمام، سجّلته. الستريك محفوظ 🔥 — أشوفك بكرة على درس جديد."
ALREADY_ENGAGED_TODAY = "خلصت تفاعلك مع درس اليوم. أشوفك بكرة 👋"

# ---------- تصعيد التذكير (nudge) ----------

NUDGE_STAGE_1 = "دقيقتين بس، افتح الرابط: {title}"
NUDGE_STAGE_2 = "لسا ما بدأت درس اليوم ({title})؟ خذ خمس دقائق وابدأ."
NUDGE_STAGE_3 = "يبدو اليوم مو يومه. نكمله بكرة؟"
NUDGE_DEFER_OK = "تمام، أشوفك بكرة 👋"

# ---------- سؤال التحقق (quiz) ----------

QUIZ_QUESTION = "سؤال سريع عشان أتأكد إنك فاهم:\n\n{question}"
QUIZ_GRADE_UNAVAILABLE = "سجّلت إجابتك، بس ما قدرت أتحقق منها الحين (مشكلة تقنية مؤقتة). نكمل عادي بكرة."

# ---------- تسليم الملفات (submissions) ----------

SUBMISSION_RECEIVED = "وصلني الملف، أراجعه... ⏳"
SUBMISSION_UNSUPPORTED = "نوع الملف هذا ما أقدر أراجعه حالياً. أرسل صورة أو PDF أو ملف نصي (.txt)."
SUBMISSION_ERROR = "صار خطأ وأنا أراجع الملف. جرب ترسله مرة ثانية بعد شوي."

# ---------- المحادثة الحرة (agent) ----------

AGENT_CANCELLED = "تمام، ما سويت شيء."

# أسئلة التوضيح لازم تُبنى من رسالة المستخدم نفسها والحقل الناقص المحدد، لا من
# قائمة قدرات ثابتة: عُطل حقيقي كان يرد على "اريد ان اعرف مصادر الكورسات" بـ
# "هل تريد تغيير وقت التذكير أو مدة الدراسة أو شيء آخر؟" — خيارات ما لها علاقة
# بالسؤال. لهذا كل قالب هنا يستقبل {text} (كلام المستخدم) أو حقلاً محدداً.
AGENT_CLARIFY_UNKNOWN = "ما ضبطت قصدك من: «{text}»\nوضّح لي بجملة وحدة وش تبيني أسوي بالضبط؟"
AGENT_CLARIFY_UNGROUNDED = (
    "فهمت من «{text}» إنك تبي {intent}، بس ما ذكرت التفاصيل بوضوح فما بغير شيء بالتخمين.\n"
    "لو هذا قصدك قول لي التفاصيل، ولو تسأل سؤال بس أجاوبك عليه."
)
AGENT_INTENT_LABELS = {
    "set_reminder_time": "تغيّر وقت التذكير اليومي",
    "reschedule_today": "تغيّر وقت إرسال الدرس القادم",
    "set_study_minutes": "تغيّر مدة الدراسة",
    "pause": "توقف التذكير مؤقتاً",
    "switch_course": "تبدّل الكورس النشط",
}
AGENT_ASK_PENDING_AGAIN = "أكمّل الإجراء المعلّق ولا ألغيه؟"
AGENT_REMINDER_ALWAYS = "تمام، بصير أذكّرك كل يوم الساعة {time} من الحين وطالع."
AGENT_REMINDER_ONCE = "تمام، بس المرة الجاية بذكّرك الساعة {time}."
AGENT_STUDY_MINUTES = "تمام، حدّثت مدة الدراسة إلى {minutes} دقيقة."
AGENT_SWITCH_COURSE = "تم، الكورس النشط الحين: {name}."
AGENT_RESCHEDULE_TODAY = "تمام، بأرسل الدرس القادم الساعة {time}."
AGENT_COURSE_NOT_FOUND = "ما لقيت كورس بهذا الاسم بالضبط. الكورسات المتاحة: {courses}"

# ---------- /insights ----------

INSIGHTS_NO_DATA = "ما عندي بيانات كافية بعد. جرب بعد كم يوم من الاستخدام."
INSIGHTS = (
    "نظرة على نمطك (آخر {days_tracked} يوم مسجّل):\n"
    "\n"
    "أكثر يوم تتخطى فيه: {busiest_day}\n"
    "متوسط وقت ردّك على الدرس: {avg_response} دقيقة\n"
    "نسبة الأيام اللي بدأت فيها بدون ما أذكّرك: {no_nudge_pct}%"
)

# ---------- التقرير الأسبوعي ----------

WEEKLY_REPORT_HEADER = "تقرير الأسبوع — {course_name}"
WEEKLY_REPORT_FALLBACK = "هذا أسبوعك بالأرقام في الصورة. استمر 💪"

STATS = (
    "وضعك في كورس {course_name}:\n"
    "خلصت: {done} من {total}\n"
    "بدأت وما كمّلت: {started}\n"
    "تخطيت: {skipped}\n"
    "باقي: {pending}\n"
    "\n"
    "🔥 الستريك الحالي: {current_streak} | الأطول: {longest_streak}"
)

PAUSE_OK = "تم، وقّفت التذكير حتى {date}. إذا حبيت تذاكر قبلها اكتب /today."
PAUSE_USAGE = "اكتبها كذا: /pause 3 — يعني وقّف التذكير 3 أيام."

NO_ACTIVE_COURSE = "ما فيه كورس نشط حالياً. ارسل لي ملف الكورس (PDF/صورة/نص) وأبني لك خطة، أو شغّل سكربت الاستيراد (الطريقة في README)."
COURSE_FINISHED = "خلصت كل دروس الكورس، ما بقي شيء أرسله لك 👏"
GENERIC_ERROR = "صار عندي خطأ تقني. جرب مرة ثانية بعد شوي."
GENERIC_ERROR_WITH_DETAIL = "صار عندي خطأ تقني. جرب مرة ثانية بعد شوي.\n(تفصيل تقني: {detail})"

# ---------- أعطال البنية التحتية (تُميَّز عن "خطأ تقني" الغامض عمداً) ----------

LLM_QUOTA_ERROR = (
    "حصة الذكاء الاصطناعي خلصت مؤقتاً (حد المزوّد اليومي/بالدقيقة). "
    "جرّب بعد شوي، وإذا تكررت كثير غيّر مفتاح Groq/Gemini أو ارفع الخطة."
)
DB_SCHEMA_BROKEN = (
    "⚠️ قاعدة البيانات ناقصة جداول أو أعمدة يحتاجها البوت، فالأوامر بتفشل.\n"
    "الحل: افتح Supabase → SQL Editor، والصق migrations/003_repair.sql كامل وشغّله، "
    "ثم migrations/004_conversation_turns.sql، "
    "ثم أرسل /health للتأكد.\n"
    "\n"
    "الناقص حالياً:\n{problems}"
)

# ---------- /health ----------

HEALTH_HEADER = "🩺 فحص حالة رفيق:"
HEALTH_DB_OK = "قاعدة البيانات: كل الجداول والأعمدة موجودة ✅"
HEALTH_DB_BROKEN = (
    "قاعدة البيانات: ناقصة ❌\n{problems}\n"
    "→ شغّل migrations/003_repair.sql ثم migrations/004_conversation_turns.sql في Supabase."
)
HEALTH_LLM = "الذكاء الاصطناعي:\n{providers}"
HEALTH_CALENDAR_LINKED = "تقويم Google: مربوط ✅"
HEALTH_CALENDAR_NOT_LINKED = "تقويم Google: غير مربوط (اختياري — /link_calendar)"
HEALTH_COURSE = "الكورس النشط: {course} ({done}/{total} درس)"
HEALTH_NO_COURSE = "الكورس النشط: ما فيه"
HEALTH_INSTANCE = "النسخة الشغّالة: {instance} — قفل النسخة الواحدة: {lock}"

# ---------- استيعاب الملفات كمصدر كورس (ingest) ----------

INGEST_RECEIVED = "وصلني الملف، أستخرج المحتوى وأبني خطة الكورس... ⏳"
INGEST_UNSUPPORTED = "نوع الملف هذا ما أقدر أحوّله لكورس. أرسل PDF أو صورة أو ملف .md أو .txt."
INGEST_EMPTY = "ما قدرت أستخرج أي محتوى مفهوم من الملف. جرب ملفاً أوضح أو بجودة أفضل."
INGEST_ERROR = "صار خطأ وأنا أبني خطة الكورس من الملف. جرب ترسله مرة ثانية بعد شوي."
INGEST_EMPTY_PLAN = "ما قدرت أطلع خطة دروس من هذا المحتوى. جرب ملفاً فيه محتوى تعليمي أوضح."
INGEST_PLAN_SUMMARY = (
    "طلعت لك خطة كورس من الملف:\n"
    "\n"
    "الاسم: {course_name}\n"
    "عدد الدروس: {count}\n"
    "\n"
    "أول 5 دروس:\n{titles}\n"
    "\n"
    "شكلها تمام؟"
)
INGEST_APPROVED = 'تم! أنشأت كورس "{name}" بـ {count} درس وخليته الكورس النشط.'
INGEST_APPROVE_ERROR = (
    "صار خطأ وأنا أحفظ الكورس بقاعدة البيانات. خطتك محفوظة ما ضاعت — "
    "اضغط [اعتمد الخطة ✅] مرة ثانية، ولو تكرر أرسل /health يقول لك وش الخلل."
)
INGEST_NO_PENDING = "ما عندي خطة كورس بانتظار قرارك حالياً. ارسل ملفاً جديداً إذا حبيت."
INGEST_ASK_EDIT_NOTE = 'تمام، اكتب التعديل اللي تبيه (مثلاً: "خلّها 15 درس بس") وأعيد التوليد.'
INGEST_REGENERATING = "تمام، أعيد توليد الخطة على ملاحظتك... ⏳"
INGEST_CANCELLED = "ألغيت الخطة. لو حبيت ترفع نفس الملف أو ملف ثاني، تفضل."

CALLBACK_UNKNOWN = "ما قدرت أفهم هذا الزر (يمكن قديم أو انتهت صلاحيته). جرب من جديد."

# ---------- تقويم Google (core/calendar.py، أوامر الوكيل) ----------

CALENDAR_NOT_CONFIGURED = "تقويم Google ما مربوط بعد. شغّل الإعداد أول (خطوات في README) ثم جرب مرة ثانية."
CALENDAR_AUTH_ERROR = "توكن تقويم Google ما عاد صالح. أعد ربط حسابك عبر /link_calendar."
CALENDAR_TRANSIENT_ERROR = "تعذّر الوصول لتقويم Google مؤقتاً. جرّب بعد دقيقة."
CALENDAR_VALIDATION_ERROR_FIELD = "فيه مشكلة في {field} اللي أرسلته للتقويم — تأكد منه وجرّب مرة ثانية."
CALENDAR_VALIDATION_ERROR_GENERIC = "فيه بيانات غير صالحة بطلب التقويم (يمكن التاريخ أو الوقت) — تأكد منها وجرّب مرة ثانية."
CALENDAR_UNEXPECTED_ERROR = "صار خطأ غير متوقع من تقويم Google. جرّب مرة ثانية بعد شوي."
CALENDAR_VALIDATION_FIELD_LABELS = {
    "duration_minutes": "مدة الحدث",
    "time": "الوقت",
    "title": "العنوان",
    "repeat": "التكرار",
}
CALENDAR_REMINDER = "⏰ تذكير: \"{title}\" بعد {minutes} دقيقة (الساعة {time})."

AGENT_EVENT_CREATED = "تم! ضفت لك بالتقويم:\n{lines}"
AGENT_NO_UPCOMING = "ما فيه أحداث قادمة في المدى اللي طلبته."
AGENT_UPCOMING_LIST = "الأحداث القادمة:\n{lines}"

# ---------- تعديل/حذف أحداث التقويم بالكلام الحر ----------

# أسئلة الحقل الناقص: نسأل عن الحقل اللي فشل استخراجه بالذات، وندرج التفاصيل
# اللي فهمناها فعلاً (العنوان) عشان السؤال يبان مرتبطاً بطلب المستخدم — بدل ما
# نعوّض الحقل الناقص بقيمة افتراضية صامتة.
AGENT_ASK_TITLE = "وش عنوان الحدث اللي تبيني أضيفه؟"
AGENT_ASK_DATE = "أي يوم بالضبط تقصد؟"
AGENT_ASK_DATE_FOR = "أي يوم بالضبط تقصد لـ«{title}»؟"
AGENT_ASK_TIME_FOR = "الساعة كم يكون «{title}»؟"
AGENT_ASK_UPDATE_CHANGES = "وش أعدّل بالضبط في «{summary}»؟"

AGENT_EVENT_CHANGE_SUMMARY = "{title} — {start}"
AGENT_CONFIRM_UPDATE_EVENT = "بدّل هذا الحدث:\n{before}\n\nإلى:\n{after}\n\nصحيح؟"
AGENT_CONFIRM_DELETE_EVENT = "أحذف هذا الحدث؟\n{summary}"
AGENT_EVENT_UPDATED = "تم التعديل: {summary}"
AGENT_EVENT_DELETED = "تم الحذف: {summary}"
AGENT_EVENT_RESTORED = "تم الاسترجاع: {summary}"

AGENT_EVENT_MULTIPLE_MATCHES = "لقيت أكثر من حدث بهذا الاسم، أيهم تقصد؟"
AGENT_EVENT_ALREADY_DELETED = "هذا الحدث محذوف أصلاً:\n{summary}\nتبي أسترجعه؟"
AGENT_EVENT_NOT_FOUND = "ما لقيت حدث بهذا الاسم. أقرب أحداثك:\n{lines}\nتقصد أحد هذي؟"
AGENT_EVENT_NOT_FOUND_OFFER_CREATE = "ما لقيت حدث بهذا الاسم عشان أعدّله. أقرب أحداثك:\n{lines}\nتقصد أحد هذي، أو أنشئه جديد؟"
AGENT_EVENT_NO_EVENTS_AT_ALL = "ما عندك أي أحداث بالتقويم أصلاً."

BTN_EVENT_CREATE_INSTEAD = "➕ أنشئه جديد"
BTN_EVENT_RESTORE = "استرجعه"

LINK_CALENDAR_USAGE = (
    "أرسلها كذا: /link_calendar <التوكن>\n"
    "احصل على التوكن بتشغيل: python -m scripts.google_auth محلياً، وابعث لي الناتج.\n"
    "لو التوكن عندك جاهز، تقدر تبعته لي الحين برسالة عادية بدون الأمر."
)
LINK_CALENDAR_OK = "تم! تقويم Google مربوط الحين. جرّب مثلاً: \"وش عندي هالأسبوع؟\""
LINK_CALENDAR_ERROR = "التوكن اللي أرسلته ما اشتغل. تأكد إنك نسخته كامل من ناتج scripts.google_auth وجرّب مرة ثانية."

# ---------- الأهداف (core/goals.py) ----------

GOAL_TYPE_LABELS = {"annual": "سنوي", "quarterly": "ربعي", "monthly": "شهري"}

AGENT_GOAL_CREATED = 'تم! أنشأت هدفك ال{type} "{title}".'
AGENT_GOAL_LINKED_COURSE = ' ربطته بكورس "{course}" — بتابع تقدمك فيه تلقائياً من دروسك.'
AGENT_GOAL_AMBIGUOUS_COURSE = " لقيت أكثر من كورس يشبه الاسم اللي ذكرته، فما ربطته بأي وحد — قول لي اسم أدق لو حبيت أربطه."
AGENT_GOAL_MANUAL_TRACKING = " بسألك عن تقدمه كل جمعة."
AGENT_GOAL_PARENT_LINKED = ' ربطته تلقائياً تحت هدفك ال{parent_type} "{parent_title}".'

GOALS_EMPTY = 'ما عندك أهداف مسجّلة حالياً. قول لي مثلاً: "هدفي الربعي أخلّص كورس رياضيات".'
GOALS_TREE_HEADER = "أهدافك:"

GOALS_CHECKIN_INTRO = "كيف تقدّم أهدافك هالأسبوع؟ 🎯"
GOALS_CHECKIN_PROMPT = "\"{title}\" — وصلت {current}/{target}. كم تقدّمت هالأسبوع؟"
GOALS_CHECKIN_DONE = "تمام، سجّلت. تقدّمك الحين: {pct}%."
GOALS_CHECKIN_NONE_OK = "ولا يهمك، الأسبوع الجاي بإذن الله 💪"

# ---------- التقارير الدورية (core/reports.py) ----------

MONTHLY_REPORT_HEADER = "📅 التقرير الشهري — {course_name} ({month})"
MONTHLY_REPORT_FALLBACK = "هذا شهرك بالأرقام، بالتفصيل بالملف المرفق. استمر 💪"

QUARTERLY_REPORT_HEADER = "📆 التقرير الربعي — {quarter}"
QUARTERLY_REPORT_FALLBACK = "هذا ربعك بالأرقام، بالتفصيل بالملف المرفق."

ANNUAL_REPORT_HEADER = "🗓️ التقرير السنوي — {year}"
ANNUAL_REPORT_FALLBACK = "هذي سنتك بالأرقام، بالتفصيل بالملف المرفق."

# ---------- /dashboard ----------

DASHBOARD = (
    "📊 لوحتك:\n"
    "\n"
    "{course_line}\n"
    "🔥 الستريك: {streak}\n"
    "\n"
    "أقرب 3 أحداث بالتقويم:\n{events_lines}\n"
    "\n"
    "أهدافك الربعية:\n{goals_lines}"
)
DASHBOARD_COURSE = "📚 {name}: {pct}% مكتمل"
DASHBOARD_NO_COURSE = "📚 ما فيه كورس نشط حالياً."
DASHBOARD_NO_EVENTS = "  ما فيه أحداث قادمة."
DASHBOARD_CALENDAR_UNAVAILABLE = "  تقويم Google ما مربوط."
DASHBOARD_NO_GOALS = "  ما فيه أهداف ربعية نشطة."

# ---------- طبقة المرشد (core/mentor.py) ----------

MENTOR_GOAL_LAGGING = (
    "⚠️ هدفك \"{title}\" متأخر: وصلت {actual}% بس المفروض تكون عند {expected}% حسب "
    "الوقت اللي مضى من الفترة. باقي {remaining} {unit} خلال {days_left} يوم — "
    "يعني تحتاج وتيرة ~{pace} بالأسبوع عشان تلحق."
)
MENTOR_WEAK_CONCEPT = (
    "لاحظت إنك أخطأت بمفهوم \"{concept}\" في {count} دروس. أجدولك مراجعة سريعة "
    "(20 دقيقة) بكرة الساعة 7 مساءً؟"
)
MENTOR_SKIP_PATTERN = "لاحظت إنك تخطّيت {count} من أصل {total} أيام تخطّي كانت يوم {weekday}. تحب تعدّل جدولك ليوم {weekday}؟"
MENTOR_STALLED_COURSE = "كورس \"{course}\" ما فيه أي تفاعل من {days} يوم. نكمله، نقلّص الوتيرة، أو نغلقه؟"
MENTOR_COURSE_CONTINUE = "يلا نكمل 💪"
MENTOR_COURSE_REDUCE = "تمام، قول لي كم دقيقة تبي للدرس وأضبطها."
MENTOR_COURSE_CLOSED = "تم إغلاق الكورس. تقدر تبدأ كورس جديد أي وقت (ارفع ملف أو استخدم سكربت الاستيراد)."
