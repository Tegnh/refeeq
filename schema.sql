-- رفيق: مخطط قاعدة البيانات (المرحلة 1)
-- شغّل هذا الملف مرة واحدة في Supabase → SQL Editor.
-- ملاحظة: البوت يستخدم مفتاح service_role الذي يتجاوز RLS،
-- لذلك لا حاجة لسياسات RLS في مشروع شخصي لمستخدم واحد.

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

-- صف واحد لكل درس (مستخدم واحد فقط)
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

-- صف واحد فقط (id ثابت = 1)
create table if not exists streaks (
    id               int primary key default 1 check (id = 1),
    current_streak   int not null default 0,
    longest_streak   int not null default 0,
    last_active_date date
);

-- صف واحد فقط (id ثابت = 1)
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

-- المرحلة 2: المهام المجدولة (تصعيد التذكير + سؤال التحقق)
create table if not exists scheduled_jobs (
    id      bigint generated always as identity primary key,
    fire_at timestamptz not null,
    type    text not null check (type in ('quiz', 'nudge')),
    payload jsonb not null default '{}',
    done    boolean not null default false
);

create index if not exists scheduled_jobs_due_idx
    on scheduled_jobs (fire_at) where not done;

-- ترقية قاعدة بيانات قائمة من المرحلة 1/2 (آمن التكرار):
alter table progress add column if not exists sent_at timestamptz;
alter table progress add column if not exists skipped_at timestamptz;

-- المرحلة 2: تسليمات الإثبات العملي (صورة / PDF / نص)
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

-- المرحلة 3: سجل يومي لأنماط الاستخدام (يغذّي /insights والتقرير الأسبوعي)
-- ملاحظة: is_survival_day زيادة بسيطة على الأعمدة الأصلية عشان تسجيل "يوم النجاة" فعلياً.
create table if not exists analytics_log (
    id                    bigint generated always as identity primary key,
    date                  date not null unique,
    started_without_nudge boolean,
    response_minutes      int,
    skip_reason           text,
    is_survival_day       boolean not null default false
);
