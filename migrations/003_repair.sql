-- رفيق: ترقية إصلاحية شاملة (003) — الصقها كاملة في Supabase → SQL Editor وشغّلها مرة واحدة.
--
-- ليش هذا الملف موجود؟
-- قاعدة البيانات الحالية كانت ناقصة أجزاء من schema.sql (جداول submissions و
-- analytics_log و sources و goals و goal_links و checkins، وأعمدة progress.sent_at
-- و progress.skipped_at). النتيجة كانت: كل أمر يلمس هذي الجداول يرجّع "صار عندي
-- خطأ تقني" لأن PostgREST يرفض الاستعلام من الأساس.
--
-- هذا الملف يعيد بناء كل شيء ناقص دفعة واحدة، وهو آمن التكرار (كل شيء فيه
-- if not exists أو on conflict do nothing) — تقدر تشغله فوق أي حالة حالية.

-- ---------- المرحلة 1: الجداول الأساسية ----------

create table if not exists courses (
    id     bigint generated always as identity primary key,
    name   text not null unique,
    active boolean not null default true
);

create table if not exists lessons (
    id             bigint generated always as identity primary key,
    course_id      bigint not null references courses (id) on delete cascade,
    lesson_no      int not null,
    title          text not null,
    url            text,
    minutes        int,
    concept        text,
    check_question text,
    answer_key     text,
    unique (course_id, lesson_no)
);

create table if not exists progress (
    id           bigint generated always as identity primary key,
    lesson_id    bigint not null unique references lessons (id) on delete cascade,
    status       text not null default 'pending'
                 check (status in ('pending', 'started', 'done', 'skipped')),
    sent_at      timestamptz,
    started_at   timestamptz,
    completed_at timestamptz,
    skipped_at   timestamptz,
    answer_text  text,
    is_correct   boolean,
    skip_reason  text
);

-- الأعمدة اللي كانت ناقصة فعلياً بقاعدة البيانات الحالية (سبب فشل /today و /stats)
alter table progress add column if not exists sent_at      timestamptz;
alter table progress add column if not exists started_at   timestamptz;
alter table progress add column if not exists completed_at timestamptz;
alter table progress add column if not exists skipped_at   timestamptz;
alter table progress add column if not exists answer_text  text;
alter table progress add column if not exists is_correct   boolean;
alter table progress add column if not exists skip_reason  text;

create table if not exists streaks (
    id               int primary key default 1 check (id = 1),
    current_streak   int not null default 0,
    longest_streak   int not null default 0,
    last_active_date date
);

create table if not exists settings (
    id                     int primary key default 1 check (id = 1),
    reminder_time          time not null default '07:00',
    study_minutes          int not null default 20,
    paused_until           date,
    active_course_id       bigint references courses (id),
    tomorrow_override_time time
);

insert into streaks (id) values (1) on conflict do nothing;
insert into settings (id) values (1) on conflict do nothing;

-- ---------- المرحلة 2: المهام المجدولة والتسليمات ----------

create table if not exists scheduled_jobs (
    id      bigint generated always as identity primary key,
    fire_at timestamptz not null,
    type    text not null,
    payload jsonb not null default '{}',
    done    boolean not null default false
);

create index if not exists scheduled_jobs_due_idx
    on scheduled_jobs (fire_at) where not done;

create table if not exists submissions (
    id               bigint generated always as identity primary key,
    lesson_id        bigint not null references lessons (id) on delete cascade,
    file_type        text not null check (file_type in ('photo', 'pdf', 'txt')),
    telegram_file_id text,
    extracted_text   text,
    is_verified      boolean,
    feedback         text,
    created_at       timestamptz not null default now()
);

-- ---------- المرحلة 3: سجل الأنماط اليومية (/insights والتقارير) ----------

create table if not exists analytics_log (
    id                    bigint generated always as identity primary key,
    date                  date not null unique,
    started_without_nudge boolean,
    response_minutes      int,
    skip_reason           text,
    is_survival_day       boolean not null default false
);

alter table analytics_log add column if not exists is_survival_day boolean not null default false;

-- ---------- المرحلة 4: الملفات كمصدر كورس (core/ingest.py) ----------

create table if not exists sources (
    id               bigint generated always as identity primary key,
    course_id        bigint not null references courses (id) on delete cascade,
    file_type        text not null check (file_type in ('pdf', 'photo', 'md', 'txt')),
    telegram_file_id text,
    title            text,
    extracted_text   text,
    created_at       timestamptz not null default now()
);

-- ---------- المرحلة 5: التقويم والأهداف ----------

create table if not exists calendar_events (
    id              bigint generated always as identity primary key,
    google_event_id text,
    title           text not null,
    start_at        timestamptz not null,
    end_at          timestamptz not null,
    linked_type     text check (linked_type in ('lesson', 'goal', 'session', 'manual')),
    linked_id       bigint,
    created_at      timestamptz not null default now()
);

alter table calendar_events alter column google_event_id drop not null;
alter table calendar_events add column if not exists description      text;
alter table calendar_events add column if not exists location         text;
alter table calendar_events add column if not exists reminder_minutes int[] not null default '{}';
alter table calendar_events add column if not exists recurrence       text;
alter table calendar_events add column if not exists deleted_at       timestamptz;
alter table calendar_events add column if not exists sync_status      text not null default 'synced';
alter table calendar_events add column if not exists sync_error       text;
alter table calendar_events add column if not exists updated_at       timestamptz not null default now();

alter table calendar_events drop constraint if exists calendar_events_sync_status_check;
alter table calendar_events add constraint calendar_events_sync_status_check
    check (sync_status in ('pending', 'synced', 'failed'));

create index if not exists calendar_events_active_idx
    on calendar_events (start_at) where deleted_at is null;

create table if not exists goals (
    id             bigint generated always as identity primary key,
    title          text not null,
    type           text not null check (type in ('annual', 'quarterly', 'monthly')),
    period_start   date not null,
    period_end     date not null,
    status         text not null default 'active' check (status in ('active', 'done', 'abandoned')),
    parent_goal_id bigint references goals (id) on delete set null,
    target_metric  numeric,
    current_value  numeric not null default 0,
    created_at     timestamptz not null default now()
);

create table if not exists goal_links (
    id          bigint generated always as identity primary key,
    goal_id     bigint not null references goals (id) on delete cascade,
    linked_type text not null check (linked_type in ('course', 'calendar_event')),
    linked_id   bigint not null
);

create table if not exists checkins (
    id             bigint generated always as identity primary key,
    goal_id        bigint not null references goals (id) on delete cascade,
    date           date not null,
    note           text,
    progress_delta numeric not null default 0
);

-- settings: رِفريش توكن Google يُحفظ هنا (يتغيّر عبر /link_calendar بدون إعادة نشر)
alter table settings add column if not exists google_refresh_token text;

-- scheduled_jobs: تتبّع الفشل + نوع 'reminder' لتذكيرات أحداث التقويم
alter table scheduled_jobs add column if not exists attempts   int not null default 0;
alter table scheduled_jobs add column if not exists last_error text;
alter table scheduled_jobs add column if not exists event_id   bigint references calendar_events (id) on delete cascade;

alter table scheduled_jobs drop constraint if exists scheduled_jobs_type_check;
alter table scheduled_jobs add constraint scheduled_jobs_type_check
    check (type in ('quiz', 'nudge', 'reminder'));

-- ---------- جديد: قفل النسخة الواحدة (core/lock.py) ----------
-- يمنع تشغيل نسختين من البوت بنفس الوقت (سبب رسائل "Conflict: terminated by
-- other getUpdates" والردود المكررة). النسخة الحيّة تجدّد heartbeat_at باستمرار،
-- وأي نسخة ثانية تنتظر بهدوء حتى تسقط الأولى بدل ما تتزاحم معها.
create table if not exists bot_lock (
    id           int primary key default 1 check (id = 1),
    instance_id  text,
    hostname     text,
    acquired_at  timestamptz,
    heartbeat_at timestamptz
);

insert into bot_lock (id) values (1) on conflict do nothing;

-- ---------- جديد: خطط الكورسات المعلّقة (core/ingest.py) ----------
-- كانت بذاكرة العملية فقط، فأي إعادة تشغيل (أو نسخة ثانية استلمت الضغطة) تفقد
-- الخطة ويرد البوت "ما عندي خطة كورس بانتظار قرارك". الحين تعيش بقاعدة البيانات.
create table if not exists pending_plans (
    chat_id          bigint primary key,
    course_name      text not null,
    lessons          jsonb not null,
    file_type        text,
    telegram_file_id text,
    title            text,
    extracted_text   text,
    awaiting_edit    boolean not null default false,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now()
);

-- ---------- ترميم البيانات: صفوف progress الناقصة ----------
-- الكورس الحالي أُنشئت دروسه لكن صفوف progress ما اكتملت (فشل الاستيعاب بالنص).
insert into progress (lesson_id, status)
select l.id, 'pending'
from lessons l
left join progress p on p.lesson_id = l.id
where p.id is null;

-- ---------- إعادة تحميل كاش السكيما عند PostgREST ----------
-- بدونها ممكن تبقى الجداول الجديدة "غير موجودة" من ناحية REST لدقائق.
notify pgrst, 'reload schema';
