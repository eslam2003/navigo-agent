"""All user-facing bot text. Arabic is Egyptian colloquial — never MSA ("عذراً، كيف يمكنني")."""

from datetime import date, datetime

from app.agent.catalog import SITES, find_service
from app.agent.intent import BookingIntent

_WEEKDAYS_AR = ["الاتنين", "التلات", "الأربع", "الخميس", "الجمعة", "السبت", "الحد"]
_TIME_AR = {"morning": "الصبح", "afternoon": "بعد الضهر", "evening": "بالليل"}

T = {
    "ar": {
        "help": (
            "أهلاً بيك! أنا NaviGo 👋\n"
            "قولّي عايز تحجز إيه بكلامك العادي، مثلاً:\n"
            "• «احجزلي أقرب ميعاد تجديد جواز سفر، ولو مفيش راقب وبلّغني»\n"
            "• «عايز كشف أسنان الأسبوع الجاي الصبح»\n\n"
            "مش هحجز ولا هدفع أي حاجة غير لما تدوس «تأكيد» بنفسك.\n"
            "🕌 وللروضة الشريفة: اكتب /rawdah — بساعدك تحجز بنفسك من تطبيق نسك وأفكّرك بالميعاد "
            "(مش بحجز نسك).\n"
            "✈️ وللطيران (تجريبي): اكتب /flight وأدوّرلك على رحلات.\n"
            "🍽️ وللمطاعم: اكتب /restaurants وأدوّرلك وأفكّرك تحجز (مش بحجز).\n"
            "الأوامر: /help /status /flight /restaurants /cancel /rawdah /myrawdah /reset /lang\n\n"
            "الخدمات المتاحة:\n{services}"
        ),
        # --- /start welcome + button menu ---
        "welcome": (
            "أهلاً بيك في NaviGo 👋\n"
            "مساعدك للسفر والمواعيد. أقدر أساعدك في:\n"
            "✈️ حجز طيران (تجريبي)\n"
            "🍽️ البحث عن مطاعم\n"
            "🕌 تذكيرات حجز الروضة الشريفة\n"
            "🗓 مواعيد تجريبية على موقع وهمي\n\n"
            "اختار من الأزرار تحت 👇 أو اكتب اللي عايزه على طول."
        ),
        "menu_mock": (
            "🗓 المواعيد دي تجريبية بالكامل على موقع وهمي (mock) — مش موقع حقيقي.\n"
            "اكتب الخدمة والتاريخ، مثلاً: «احجزلي تجديد جواز يوم ١٥».\n"
            "⚠️ تجريبي للعرض بس — مش هحجز ولا هدفع غير لما تدوس «تأكيد»."
        ),
        "menu_settings": "⚙️ الإعدادات — اختار:",
        "btn_menu_flight": "✈️ حجز طيران",
        "btn_menu_restaurants": "🍽️ مطاعم",
        "btn_menu_rawdah": "🕌 مساعد الروضة",
        "btn_menu_mock": "🗓 مواعيد (تجريبي)",
        "btn_menu_requests": "📋 طلباتي",
        "btn_menu_settings": "⚙️ إعدادات",
        "btn_menu_help": "❓ مساعدة",
        "btn_settings_lang": "🌐 اللغة",
        "btn_settings_mode": "🧭 طريقة الحجز",
        "delete_confirm": (
            "⚠️ ده هيمسح كل بياناتك عندنا: الطلبات، وجلسات الدخول المحفوظة، والمحادثة، "
            "وإعداداتك، ويلغي أي طلب شغال. مش هينفع نرجّعها.\n"
            "(بيفضل بس سطر في سجل الأمان فيه رقمك وإنك مسحت بياناتك.)\nمتأكد؟"
        ),
        "btn_delete_yes": "🗑 أيوه امسح كل حاجة",
        "btn_delete_no": "لأ، سيبها",
        "delete_done": "✅ اتمسح كل حاجة: {requests} طلب، و{sessions} جلسة دخول.",
        "delete_kept": "تمام، ماسحتش حاجة.",
        "lang_choose": "تحب أكلّمك بأنهي لغة؟",
        "lang_set": "تمام، هكلّمك بالعربي من هنا ورايح 👌",
        "lang_auto": "تمام، هرد عليك باللغة اللي بتكتب بيها 👌",
        "access_denied": (
            "أهلاً 👋 البوت ده لسه في مرحلة تجريبية ومتاح لمستخدمين محددين بس.\n"
            "بعتّ طلبك للمسؤول، ولو اتوافق عليه هبلّغك هنا."
        ),
        "access_denied_short": "البوت متاح لمستخدمين محددين بس.",
        "access_request": (
            "🔐 مستخدم جديد عايز يستخدم البوت.\nID: {uid}\nتوافق؟ (أو /approve {uid})"
        ),
        "access_approved_admin": "✅ تمام، المستخدم {uid} بقى مسموح له.",
        "access_approved_user": "✅ تمت الموافقة! تقدر تستخدم البوت دلوقتي. ابعت /help تعرف إزاي.",
        "access_revoked_admin": "🚫 المستخدم {uid} اتشال، واتلغى {n} طلب شغال ليه.",
        "access_env_user": "المستخدم {uid} مسموح له من ملف ‎.env، شيله من هناك.",
        "admin_only": "الأمر ده للمسؤول بس.",
        "admin_usage": "الاستخدام: /{cmd} <telegram_id>",
        "users_list": "المستخدمين المسموح لهم ({n}):\n{ids}",
        "rate_limited": "⏳ براحة شوية 🙂 استنى ثواني وابعت تاني.",
        "too_long": "الرسالة طويلة أوي (أقصى حد {max} حرف). اختصرها شوية لو سمحت.",
        "too_many_active": (
            "عندك {n} طلبات شغالة بالفعل، وده أقصى عدد. استنى واحد يخلص، أو الغيه بـ /cancel."
        ),
        "invalid_login_input": "القيمة دي مش مظبوطة. جرّب تاني.",
        "invalid_otp": "الكود لازم يكون أرقام بس (من 4 لـ 8 أرقام). ابعته تاني.",
        "mode_choose": "أشتغل على الموقع بأنهي طريقة؟\nدلوقتي: {current}",
        "mode_set": "تمام، هشتغل بطريقة: {mode}",
        "mode_playwright": "العادية (Playwright، من غير ذكاء اصطناعي)",
        "mode_browser_use": "الذكية (browser-use، بتستهلك طلبات ذكاء اصطناعي)",
        "mode_default": "الافتراضية: {mode}",
        "llm_budget_reached": (
            "⚠️ وقفت المحاولة دي عشان وصلت للحد الأقصى من خطوات الذكاء الاصطناعي المسموح بيها "
            "للطلب الواحد. ما اتحجزش حاجة.\nجرّب تاني بعدين، أو ارجع للطريقة العادية بـ /mode."
        ),
        "processing": "جاري المعالجة… ⏳",
        "ask_service": "تمام 👌 بس قولّي الأول عايز تحجز في أنهي خدمة؟\n{services}",
        "ask_date": "حلو، {service}. تحب ميعاد في يوم معيّن، ولا أقرب ميعاد متاح وخلاص؟",
        "summary_head": "تمام، فهمت إنك عايز:",
        "f_service": "• الخدمة: {v}",
        "f_date": "• الميعاد: {v}",
        "f_time": "• الوقت: {v}",
        "f_monitor": "• لو مفيش مواعيد: أحفظ طلبك وأراقبلك",
        "nearest": "أقرب ميعاد متاح",
        "confirm_q": "مظبوط كده؟ (اكتب «اه» أو قولّي أغيّر إيه)",
        "starting": (
            "تمام 🚀 ببدأ دلوقتي: هدخل موقع الحجز وأدوّر على المواعيد.\n"
            "مش هحجز أي حاجة غير لما تأكّد بنفسك."
        ),
        "closing": "العفو 🙏 لو احتجت أي حاجة تانية قولّي.",
        "already_active": "الطلب ده شغال بالفعل 👍 مش هكرره.\n{status}",
        "monitor_saved": "تمام 👍 هراقبلك المواعيد وأبلّغك أول ما ميعاد مناسب يفضى.",
        "slot_found_notice": "🔔 ظهر ميعاد جديد لطلب {service}! ثانية واحدة أجهّزهولك…",
        "login_needed_notice": (
            "⚠️ الدخول بتاعك على {site} خلص، فوقفت المراقبة مؤقتاً.\nمحتاج تسجّل دخول تاني عشان أكمّل."
        ),
        "no_monitor": "ماشي، مش هراقب. لو احتجت حاجة قولّي.",
        "what_to_change": "ماشي، قولّي أغيّر إيه بالظبط؟ (الخدمة، اليوم، ولا الوقت)",
        "unknown": ("معلش مش فاهم قصدك 😅 قولّي عايز تحجز إيه، مثلاً: «احجزلي أقرب ميعاد كشف أسنان»"),
        "status_empty": "مفيش طلبات شغالة دلوقتي.",
        "status_head": "طلباتك الشغالة:",
        "status_item": "{n}) {service} — {date}{time}\n   المراقبة: {monitor}\n   الحالة: {state}",
        "status_draft": "وعندك طلب لسه ما أكّدتوش:\n{summary}",
        "status_booked_head": "اتحجزلك في آخر 24 ساعة:",
        "status_booked_item": "✅ {service} — 📅 {when}\n   رقم الحجز: {ref}",
        "monitor_superseded": "ووقفت مراقبة طلب {service} التاني، عشان خلاص اتحجزلك 👍",
        "mon_pending": "هتبدأ حالاً",
        "mon_on": "شغالة 👀",
        "mon_off": "لأ",
        "st_searching": "بدوّر على مواعيد",
        "st_awaiting_login": "مستني تسجيل الدخول",
        "st_awaiting_confirmation": "لقيت ميعاد ومستني تأكيدك",
        "st_awaiting_payment": "مستني موافقتك على الدفع",
        "st_monitoring_pending": "محفوظ، والمراقبة هتبدأ حالاً",
        "st_monitoring": "براقب المواعيد",
        "cancelled": "تمام، لغيت الطلب. لو عايز حاجة تانية قولّي.",
        "nothing_to_cancel": "مفيش طلبات شغالة ألغيها.",
        "reset": "تمام، بدأنا من الأول 👌",
        "heuristic_note": "(الذكاء الاصطناعي عليه ضغط دلوقتي، ففهمت طلبك بطريقة مبسطة.)",
        # ---- login (chat credentials: testing only)
        "test_mode_warning": (
            "⚠️ تنبيه: تسجيل الدخول بالباسورد هنا في الشات ده للتجربة بس على موقع الاختبار.\n"
            "مش هخزّن الباسورد ولا هكتبه في أي لوج، وهمسح رسالته على طول.\n"
            "للمواقع الحقيقية هنستخدم طريقة تسجّل فيها دخولك انت بنفسك."
        ),
        "ask_username": "محتاج أسجّل دخول على {site} بحسابك. ابعتلي اسم المستخدم:",
        "ask_password": "تمام. ابعتلي الباسورد (همسح رسالتك على طول):",
        "ask_password_again": "تمام. ابعتلي الباسورد تاني عشان أكمّل (مش بخزّنه):",
        "ask_otp": "الموقع بعت كود تأكيد (OTP) على موبايلك. ابعتهولي:",
        "ask_captcha": (
            "الموقع طالب CAPTCHA. حلّها انت من الصورة دي وابعتلي الإجابة:\n"
            "(الصورة من الموقع نفسه، وممكن يظهر فيها جزء من الصفحة.)"
        ),
        "bad_credentials": "اسم المستخدم أو الباسورد غلط. نجرب تاني، ابعت اسم المستخدم:",
        "wrong_otp": "الكود ده غلط، ابعته تاني:",
        "login_failed": "معلش، تسجيل الدخول ما نجحش بعد كذا محاولة. ابعت طلبك تاني لما تحب نجرب.",
        "login_ok": "دخلت ✅ بدوّر على المواعيد…",
        "delete_failed": "⚠️ مقدرتش أمسح رسالة الباسورد من الشات. امسحها انت من فضلك.",
        "provider_not_allowed": (
            "الموقع ده لسه مش متاح للدخول من هنا. محتاجين موافقة وطريقة دخول آمنة الأول."
        ),
        # ---- booking flow
        "slot_offer": "لقيت ميعاد 🎯\n{service}\n📅 {when}\n\nأحجزه؟",
        "btn_confirm": "✅ تأكيد",
        "btn_reject": "❌ رفض",
        "btn_keep": "🔄 دوّر على غيره",
        "payment_q": (
            "⚠️ الخدمة دي ليها رسوم {fee}. توافق على الدفع؟\nمش هدفع أي حاجة غير بموافقتك."
        ),
        "payment_q_unknown": (
            "⚠️ الخدمة دي ليها رسوم. توافق على الدفع؟\nمش هدفع أي حاجة غير بموافقتك."
        ),
        "btn_pay": "💳 أوافق على الدفع",
        "btn_nopay": "إلغاء",
        "booked": "تم الحجز ✅\nرقم الحجز: {ref}\n{service}\n📅 {when}",
        "booked_dup": "الميعاد ده محجوز لك بالفعل ✅ رقم الحجز: {ref}",
        "no_slots_offer": (
            "مفيش مواعيد متاحة دلوقتي للطلب ده 😕\n"
            "تحب أراقبلك المواعيد وأبلّغك أول ما ميعاد يفضى؟ (اه / لا)"
        ),
        "monitoring_saved_auto": (
            "مفيش مواعيد مناسبة دلوقتي. طلبك محفوظ وهراقبلك المواعيد 👀 وهبلّغك أول ما ميعاد يفضى."
        ),
        "rejected": "تمام، مش هحجز الميعاد ده. لو عايز حاجة تانية قولّي.",
        "payment_declined": "تمام، لغيت الحجز ومدفعتش أي حاجة.",
        "login_cancelled": "تمام، وقفت الطلب.",
        "failed": "معلش حصلت مشكلة وأنا بحجز 😕 جرب تاني كمان شوية.",
        "btn_done": "تمام 👍",
        "btn_expired": "الزرار ده اتنفّذ قبل كده أو خلص وقته.",
        # --- Rawdah reminder assistant (never touches Nusuk; steps mirror
        #     docs/nusuk-investigation.md) ---
        "rawdah_info": (
            "🕌 حجز تصريح الروضة الشريفة بيتم من تطبيق نسك بنفسك. أنا مش بحجز ولا بدخل حسابك، "
            "وأنا هنا بس أساعدك وأفكّرك.\n\n"
            "الخطوات في التطبيق:\n"
            "1) افتح تطبيق نسك واعمل تسجيل دخول.\n"
            "2) من الخدمات اختار «تصريح زيارة الروضة الشريفة».\n"
            "3) اختار اليوم والوقت من المتاح.\n"
            "4) أصدر التصريح. ولو مفيش مواعيد، التطبيق فيه حجز فوري وقائمة انتظار.\n\n"
            "اتأكد الأول:\n"
            "• حسابك في نسك مفعّل وموثّق.\n"
            "• جواز سفرك وبياناتك مربوطة بالحساب.\n\n"
            "حمّل تطبيق نسك:\n"
            "• آيفون: https://apps.apple.com/app/id6469515422\n"
            "• أندرويد: https://play.google.com/store/apps/details?id=com.moh.nusukapp\n\n"
            "عايزني أفكّرك؟ اكتب مثلاً «فكرني بكرة الساعة ٩ الصبح أحجز الروضة»، أو قولّي ميعاد "
            "تصريحك عشان أفكّرك قبله: «ميعاد تصريحي بكرة ١٠ الصبح».\n"
            "⚠️ ومتبعتش هنا باسورد ولا OTP ولا رقم جواز/هوية — مش محتاجهم خالص."
        ),
        "rawdah_once_set": (
            "⏰ تمام، هفكّرك {when} تحجز الروضة من تطبيق نسك. شوف تذكيراتك بـ /myrawdah."
        ),
        "rawdah_previsit_set": (
            "⏰ تمام، سجّلت ميعاد تصريحك: {when}. هفكّرك قبله بـ {offsets}. /myrawdah للتفاصيل."
        ),
        "rawdah_previsit_too_soon": (
            "ميعاد تصريحك ({when}) قريّب أوي، مفيش وقت لتنبيه قبله. لو عايز تنبيه في وقت معيّن "
            "اكتب «فكرني ...»."
        ),
        "rawdah_needs_time": (
            "قولّي الميعاد بالظبط كده: «بكرة الساعة ٩ الصبح»، أو «النهارده ٥ العصر»، "
            "أو «بعد ساعتين»."
        ),
        "rawdah_past": "الميعاد ده عدّى خلاص ⏳ اديني ميعاد في المستقبل.",
        "rawdah_too_far": "الميعاد بعيد أوي (أقصى {days} يوم). قرّبه شوية.",
        "rawdah_limit": "عندك {n} تذكيرات وده الحد الأقصى. امسح واحد الأول بـ /myrawdah.",
        "rawdah_list_head": "🗓 تذكيراتك:",
        "rawdah_list_item": "{n}) {desc} — {when}",
        "rawdah_kind_restaurant": "🍽️ حجز مطعم",
        "rawdah_list_empty": (
            "مفيش عندك تذكيرات للروضة دلوقتي. اكتب /rawdah تعرف إزاي تحجز، أو «فكرني ...»."
        ),
        "rawdah_kind_once": "تذكير",
        "rawdah_kind_previsit": "قبل ميعاد التصريح",
        "btn_rawdah_cancel": "🗑 امسح",
        "rawdah_cancelled": "تمام، مسحت التذكير ده.",
        "rawdah_cancel_notfound": "التذكير ده مش موجود أو خلص خلاص.",
        "rawdah_refuse_personal": (
            "🚫 بلاش تبعت بياناتك السرية هنا (باسورد/OTP/رقم جواز/هوية/تأشيرة). أنا مش بحجز ولا "
            "محتاج أي بيانات منها، واحجز بنفسك من تطبيق نسك. (ماحفظتش رسالتك.)"
        ),
        "rawdah_due_once": "🔔 افتكر تحجز تصريح الروضة الشريفة من تطبيق نسك 🕌",
        "rawdah_due_previsit": "🔔 فاضل {lead} على ميعاد زيارتك للروضة الشريفة 🕌 جهّز نفسك.",
        "flight_pick_origin": "من فين؟ 🛫 اختار المطار أو اكتبه:",
        "flight_pick_destination": "لفين؟ 🛬 اختار المطار أو اكتبه:",
        "flight_pick_date": "إمتى؟ 📅",
        "flight_pick_pax": "كام راكب؟ 👤",
        "flight_type_origin": "اكتب مدينة أو مطار القيام (مثلاً «القاهرة» أو CAI):",
        "flight_type_destination": "اكتب مدينة أو مطار الوصول (مثلاً «جدة» أو JED):",
        "flight_type_date": "اكتب التاريخ (مثلاً «بكرة» أو 2026-12-15):",
        "flight_unknown_place": (
            "معرفتش المكان ده. اكتب كود IATA (زي CAI) أو اسم مدينة معروفة، أو اختار من القايمة."
        ),
        "flight_unknown_date": "معرفتش التاريخ. اكتب زي «بكرة» أو 2026-12-15.",
        "flight_date_past": "التاريخ ده عدّى. اكتب تاريخ قادم.",
        "flight_searching": "بدوّر على رحلات {origin} ← {dest} يوم {date}… ⏳",
        "flight_no_token": (
            "🔧 بحث الطيران لسه مش مفعّل (مفيش توكن Duffel تجريبي متظبّط). كلّم المالك."
        ),
        "flight_no_offers": (
            "ملقيتش رحلات {origin} ← {dest} يوم {date}. جرّب تاريخ تاني أو مطار تاني."
        ),
        "flight_error": "حصل خطأ وأنا بدوّر على الرحلات. جرّب كمان شوية.",
        "flight_results_head": "لقيت رحلات {origin} ← {dest} يوم {date} لـ {pax} (test mode):",
        "flight_offer": (
            "{n}. ✈️ {airline}\n   {dep_date} {dep_time} ← {arr_time}  ({info})\n   💰 {price} {cur}"
        ),
        "flight_stops_direct": "مباشر",
        "flight_stops_n": "{n} ترانزيت",
        "flight_dur_hm": "{h}س {m}د",
        "flight_pax_one": "راكب واحد",
        "flight_pax_many": "{n} ركاب",
        "flight_note_test": (
            "ℹ️ أسعار ومواعيد تجريبية من طيران Duffel التجريبي (ZZ)، مش حقيقية.\n"
            "دوس «احجز» على أي رحلة لحجز تجريبي (test mode، من غير فلوس حقيقية)."
        ),
        "btn_flight_book": "✈️ احجز {n}",
        "flight_book_review": (
            "🧾 مراجعة الحجز التجريبي:\n"
            "✈️ {airline}\n"
            "{origin} ← {dest} — {dep_date} {dep_time} ← {arr_time}\n"
            "({info})\n"
            "👤 الركاب: {pax}\n"
            "💰 {price} {cur}\n\n"
            "بيانات الراكب: بيانات تجريبية ثابتة (Test Traveller)، مش بياناتك الحقيقية.\n"
            "⚠️ ده حجز تجريبي على test mode — مش بفلوس حقيقية ومش تذكرة فعلية.\n"
            "تأكّد؟"
        ),
        "btn_flight_confirm": "✅ أكّد الحجز التجريبي",
        "btn_flight_book_cancel": "✖️ إلغاء",
        "flight_booking": "بعمل الحجز التجريبي… ⏳",
        "flight_booked": (
            "تم الحجز التجريبي ✅\n"
            "رقم الحجز (PNR): {ref}\n"
            "{origin} ← {dest}\n"
            "ℹ️ حجز تجريبي على Duffel test mode — مش تذكرة حقيقية ومدفعتش أي حاجة."
        ),
        "flight_already_booked": "الرحلة دي محجوزة لك بالفعل ✅ رقم الحجز: {ref}",
        "flight_book_cancelled": "تمام، لغيت الحجز. العروض لسه موجودة لو غيّرت رأيك.",
        "flight_book_expired": "العروض دي خلص وقتها ⏳ دوّر من تاني بـ /flight.",
        "flight_offer_expired": (
            "العرض ده خلص وقته على Duffel ⏳ العروض بتبور بسرعة — دوّر تاني بـ /flight واحجز بسرعة."
        ),
        "flight_price_changed": (
            "سعر الرحلة اتغيّر من ساعة البحث 💱 دوّر تاني بـ /flight عشان تشوف السعر الجديد."
        ),
        "flight_order_invalid": (
            "فيه مشكلة في بيانات الحجز التجريبي من ناحيتنا 😕 بلّغ المالك (مش مشكلة منك)."
        ),
        "flight_order_error": (
            "رجع خطأ من Duffel وأنا بعمل الحجز 😕 جرّب تاني كمان شوية بـ /flight."
        ),
        "flight_cancelled": "تمام، لغيت البحث. ✋",
        "btn_flight_type": "✏️ اكتب",
        "btn_flight_today": "النهارده",
        "btn_flight_tomorrow": "بكرة",
        "btn_flight_after": "بعد بكرة",
        "btn_flight_week": "الأسبوع الجاي",
        "btn_flight_cancel": "✖️ إلغاء",
        # --- Restaurant discovery (Google Places; discovery only, never books) ---
        "rest_word": "مطاعم",
        "rest_prompt": (
            "دوّرلك على مطاعم 🍽️ اكتب بتدوّر على إيه وفين، مثلاً:\n"
            "• «مطاعم إيطالي في دبي»\n"
            "• «مطاعم سي فود قريبة مني»\n"
            "• «مطاعم في القاهرة»"
        ),
        "rest_need_location": (
            "تمام 📍 ابعتلي موقعك (📎 → Location) أو اكتب اسم المدينة اللي عايز تدوّر فيها."
        ),
        "rest_searching": "⏳ بدوّر على مطاعم… ممكن تاخد شوية",
        "rest_geocode_fail": "ملقيتش المكان ده على الخريطة 🗺️ اكتب اسم مدينة أوضح، أو ابعت موقعك.",
        "rest_busy": "السيرفر المجاني زحمة دلوقتي 🙏 جرّب تاني بعد دقيقة.",
        "rest_unreachable": "مش قادر أوصل لخدمة المطاعم دلوقتي 🌐 جرّب تاني كمان شوية.",
        "rest_no_results": "ملقيتش مطاعم بالمواصفات دي. جرّب منطقة أكبر جنبك أو نوع أكل تاني.",
        "rest_error": "حصل خطأ وأنا بدوّر على المطاعم. جرّب كمان شوية.",
        "rest_cancelled": "تمام، وقفت البحث عن مطاعم. ابعت /restaurants لما تحب تدوّر تاني.",
        "rest_cuisine_unavailable": (
            "النوع اللي طلبته مش متسجّل كتصنيف على الخريطة، فجبتلك كل المطاعم في المنطقة دي:"
        ),
        "rest_q_menu": (
            "مفيش مصدر قانوني لمنيو أو أسعار المطاعم، فمعلش مش قادر أجيبهم 🙏 "
            "بس دي بيانات المطعم ولينك الخريطة، تقدر تفتحه وتشوف المنيو بنفسك:"
        ),
        "rest_q_hours": (
            "بعرض مواعيد العمل بس لما حد يكون ضايفها على الخريطة، ومش بقدر أأكد «فاتح دلوقتي». "
            "افتح لينك المطعم وتأكد بنفسك:"
        ),
        "rest_q_unknown": (
            "المعلومة دي مش موجودة في بيانات الخرايط اللي بستخدمها. أقدر أعرض الاسم والنوع "
            "والعنوان والمواعيد (لو متسجلة) ولينك الخريطة بس. دي المطاعم تاني:"
        ),
        "rest_results_head": "لقيتلك المطاعم دي 🍽️:",
        "rest_attribution": (
            "ℹ️ البيانات من OpenStreetMap — أنا بدوّر بس، الحجز بتعمله بنفسك. "
            "(التقييمات مش متوفرة في المصدر ده.)"
        ),
        "btn_rest_remind": "🔔 فكّرني أحجز {n}",
        "rest_expired": "القايمة دي خلص وقتها ⏳ دوّر من تاني بـ /restaurants.",
        "rest_rem_limit": "عندك {n} تذكيرات وده الحد الأقصى. امسح واحد الأول بـ /myrawdah.",
        "rest_rem_when": (
            "تمام 🔔 تحب أفكّرك امتى تحجز ترابيزة في «{name}»؟\n"
            "اكتب الوقت، مثلاً «بكرة الساعة ٨ بالليل» أو «النهارده ٦ العصر»."
        ),
        "rest_rem_needs_time": (
            "قولّي الوقت بالظبط كده: «بكرة الساعة ٨ بالليل»، أو «النهارده ٦»، أو «بعد ساعتين»."
        ),
        "rest_rem_past": "الوقت ده عدّى خلاص ⏳ اديني وقت في المستقبل.",
        "rest_rem_too_far": "الوقت ده بعيد أوي (أقصى {days} يوم). قرّبه شوية.",
        "rest_rem_set": "⏰ تمام، هفكّرك تحجز في «{name}» {when}. شوف تذكيراتك بـ /myrawdah.",
        "rest_rem_due": "🔔 افتكر تحجز ترابيزة 🍽️\n{note}",
    },
    "en": {
        "help": (
            "Hi! I'm NaviGo 👋\n"
            "Tell me what you want to book in plain words, e.g.:\n"
            '• "Book the nearest passport renewal slot; if none, monitor and notify me"\n'
            '• "Dental check-up next week, mornings"\n\n'
            "I never book or pay without you pressing Confirm.\n"
            "🕌 For Al-Rawdah: send /rawdah — I help you book it yourself in the Nusuk app and "
            "remind you (I don't book Nusuk).\n"
            "✈️ Flights (test): send /flight and I'll search flights for you.\n"
            "🍽️ Restaurants: send /restaurants to find places and remind you to book (I don't "
            "book).\n"
            "Commands: /help /status /flight /restaurants /cancel /rawdah /myrawdah /reset "
            "/lang\n\n"
            "Available services:\n{services}"
        ),
        # --- /start welcome + button menu ---
        "welcome": (
            "Welcome to NaviGo 👋\n"
            "Your travel & appointments helper. I can help with:\n"
            "✈️ Flight booking (demo)\n"
            "🍽️ Finding restaurants\n"
            "🕌 Al-Rawdah booking reminders\n"
            "🗓 Demo appointments on a mock site\n\n"
            "Pick a button below 👇 or just type what you need."
        ),
        "menu_mock": (
            "🗓 These appointments are a full DEMO on a mock site — not a real service.\n"
            'Type the service and date, e.g. "book a passport renewal on the 15th".\n'
            "⚠️ Demo only — I never book or pay until you press Confirm."
        ),
        "menu_settings": "⚙️ Settings — choose:",
        "btn_menu_flight": "✈️ Flights",
        "btn_menu_restaurants": "🍽️ Restaurants",
        "btn_menu_rawdah": "🕌 Rawdah helper",
        "btn_menu_mock": "🗓 Appointments (demo)",
        "btn_menu_requests": "📋 My requests",
        "btn_menu_settings": "⚙️ Settings",
        "btn_menu_help": "❓ Help",
        "btn_settings_lang": "🌐 Language",
        "btn_settings_mode": "🧭 Booking mode",
        "delete_confirm": (
            "⚠️ This deletes all your data here: requests, saved login sessions, the "
            "conversation and your settings, and cancels any active request. It can't be undone.\n"
            "(Only a security-log line with your ID and the fact that you deleted your data "
            "remains.)\nAre you sure?"
        ),
        "btn_delete_yes": "🗑 Yes, delete everything",
        "btn_delete_no": "No, keep it",
        "delete_done": "✅ Deleted: {requests} request(s) and {sessions} login session(s).",
        "delete_kept": "OK, nothing was deleted.",
        "lang_choose": "Which language should I use?",
        "lang_set": "OK, I'll talk to you in English from now on 👌",
        "lang_auto": "OK, I'll reply in whatever language you write in 👌",
        "access_denied": (
            "Hi 👋 This bot is in a private beta and only available to approved users.\n"
            "I've sent your request to the admin. I'll let you know here if it's approved."
        ),
        "access_denied_short": "This bot is only available to approved users.",
        "access_request": (
            "🔐 A new user wants to use the bot.\nID: {uid}\nApprove? (or /approve {uid})"
        ),
        "access_approved_admin": "✅ OK, user {uid} is now allowed.",
        "access_approved_user": "✅ You're approved! You can use the bot now. Send /help to start.",
        "access_revoked_admin": "🚫 User {uid} removed; {n} active request(s) cancelled.",
        "access_env_user": "User {uid} is allowed in .env; remove them there.",
        "admin_only": "This command is for the admin only.",
        "admin_usage": "Usage: /{cmd} <telegram_id>",
        "users_list": "Allowed users ({n}):\n{ids}",
        "rate_limited": "⏳ Easy there 🙂 Please wait a few seconds and try again.",
        "too_long": "That message is too long (max {max} characters). Please shorten it.",
        "too_many_active": (
            "You already have {n} active requests, which is the maximum. Wait for one to "
            "finish, or cancel with /cancel."
        ),
        "invalid_login_input": "That value doesn't look right. Please try again.",
        "invalid_otp": "The code must be digits only (4 to 8 digits). Please send it again.",
        "mode_choose": "How should I work on the site?\nNow: {current}",
        "mode_set": "OK, I'll use: {mode}",
        "mode_playwright": "standard (Playwright, no AI)",
        "mode_browser_use": "smart (browser-use, uses AI calls)",
        "mode_default": "default: {mode}",
        "llm_budget_reached": (
            "⚠️ I stopped this attempt because it reached the maximum number of AI steps allowed "
            "per request. Nothing was booked.\nTry again later, or switch back with /mode."
        ),
        "processing": "Processing… ⏳",
        "ask_service": "Sure 👌 Which service do you want to book?\n{services}",
        "ask_date": "Got it, {service}. Any specific day, or just the nearest available slot?",
        "summary_head": "Here's what I understood:",
        "f_service": "• Service: {v}",
        "f_date": "• Date: {v}",
        "f_time": "• Time: {v}",
        "f_monitor": "• If nothing is free: save the request and monitor",
        "nearest": "nearest available",
        "confirm_q": 'Is that right? (reply "yes" or tell me what to change)',
        "starting": (
            "On it 🚀 I'll log in to the booking site and look for slots.\n"
            "Nothing gets booked until you confirm."
        ),
        "closing": "You're welcome 🙏 Tell me if you need anything else.",
        "already_active": "That request is already in progress 👍 I won't duplicate it.\n{status}",
        "monitor_saved": "Done 👍 I'll monitor slots and notify you as soon as one opens.",
        "slot_found_notice": "🔔 A new slot appeared for {service}! One moment…",
        "login_needed_notice": (
            "⚠️ Your login on {site} expired, so monitoring is paused.\n"
            "Please log in again so I can continue."
        ),
        "no_monitor": "OK, no monitoring. Just tell me if you need anything.",
        "what_to_change": "OK, what should I change? (service, day, or time)",
        "unknown": (
            'Sorry, I didn\'t get that 😅 Tell me what to book, e.g. "nearest dental check-up".'
        ),
        "status_empty": "You have no active requests.",
        "status_head": "Your active requests:",
        "status_item": (
            "{n}) {service} — {date}{time}\n   Monitoring: {monitor}\n   Status: {state}"
        ),
        "status_draft": "And a request you haven't confirmed yet:\n{summary}",
        "status_booked_head": "Booked in the last 24 hours:",
        "status_booked_item": "✅ {service} — 📅 {when}\n   Reference: {ref}",
        "monitor_superseded": (
            "I also stopped monitoring your other {service} request, since it's booked 👍"
        ),
        "mon_pending": "starting now",
        "mon_on": "running",
        "mon_off": "no",
        "st_searching": "looking for slots",
        "st_awaiting_login": "waiting for login",
        "st_awaiting_confirmation": "found a slot, waiting for your confirmation",
        "st_awaiting_payment": "waiting for your payment approval",
        "st_monitoring_pending": "saved, monitoring starts now",
        "st_monitoring": "monitoring slots",
        "cancelled": "OK, request cancelled.",
        "nothing_to_cancel": "You have no active requests to cancel.",
        "reset": "OK, starting over 👌",
        "heuristic_note": "(The AI is busy right now, so I used a simpler parser.)",
        "test_mode_warning": (
            "⚠️ Note: logging in with a password in this chat is for testing on the mock site only."
            "\nI never store or log the password and I delete that message right away.\n"
            "Real sites will use a flow where you log in yourself."
        ),
        "ask_username": "I need to log in to {site} with your account. Send your username:",
        "ask_password": "Thanks. Now send your password (I'll delete the message right away):",
        "ask_password_again": "Thanks. Please send the password again to continue (not stored):",
        "ask_otp": "The site sent a verification code (OTP) to your phone. Send it here:",
        "ask_captcha": (
            "The site shows a CAPTCHA. Please solve it from this image and reply:\n"
            "(The picture comes from the site itself and may show part of the page.)"
        ),
        "bad_credentials": "Wrong username or password. Let's retry — send your username:",
        "wrong_otp": "That code is wrong, please send it again:",
        "login_failed": "Sorry, login failed after several attempts. Try again later.",
        "login_ok": "Logged in ✅ Looking for slots…",
        "delete_failed": "⚠️ I couldn't delete your password message. Please delete it yourself.",
        "provider_not_allowed": (
            "Logging in to this site from here isn't enabled yet; it needs approval and a safe "
            "login method first."
        ),
        "slot_offer": "Found a slot 🎯\n{service}\n📅 {when}\n\nBook it?",
        "btn_confirm": "✅ Confirm",
        "btn_reject": "❌ Reject",
        "btn_keep": "🔄 Keep searching",
        "payment_q": (
            "⚠️ This service has a fee of {fee}. Approve the payment?\n"
            "I won't pay anything without your approval."
        ),
        "payment_q_unknown": (
            "⚠️ This service has a fee. Approve the payment?\n"
            "I won't pay anything without your approval."
        ),
        "btn_pay": "💳 Approve payment",
        "btn_nopay": "Cancel",
        "booked": "Booked ✅\nReference: {ref}\n{service}\n📅 {when}",
        "booked_dup": "This slot is already booked for you ✅ Reference: {ref}",
        "no_slots_offer": (
            "No slots available right now 😕\n"
            "Want me to monitor and notify you as soon as one opens? (yes / no)"
        ),
        "monitoring_saved_auto": (
            "No matching slots right now. Your request is saved and I'm monitoring slots 👀 "
            "I'll notify you as soon as one opens."
        ),
        "rejected": "OK, I won't book that slot. Tell me if you need anything else.",
        "payment_declined": "OK, booking cancelled and nothing was paid.",
        "login_cancelled": "OK, I stopped the request.",
        "failed": "Sorry, something went wrong while booking 😕 Please try again in a bit.",
        "btn_done": "OK 👍",
        "btn_expired": "This button was already used or has expired.",
        # --- Rawdah reminder assistant (never touches Nusuk) ---
        "rawdah_info": (
            "🕌 A Rawdah permit is booked by you, in the Nusuk app. I never book and never sign "
            "into your account — I only help and remind you.\n\n"
            "Steps in the app:\n"
            "1) Open the Nusuk app and sign in.\n"
            '2) Under services, choose "Permit to visit Al-Rawdah Al-Sharifah".\n'
            "3) Pick an available date and time.\n"
            "4) Issue the permit. If none are free, the app has instant booking and a waitlist.\n\n"
            "Check first:\n"
            "• Your Nusuk account is active and verified.\n"
            "• Your passport/details are linked to the account.\n\n"
            "Get the app:\n"
            "• iPhone: https://apps.apple.com/app/id6469515422\n"
            "• Android: https://play.google.com/store/apps/details?id=com.moh.nusukapp\n\n"
            'Want a reminder? Say e.g. "remind me tomorrow 9am to book Rawdah", or tell me your '
            'permit time so I remind you before it: "my permit is tomorrow 10am".\n'
            "⚠️ Never send a password, OTP or passport/ID number here — I don't need them."
        ),
        "rawdah_once_set": (
            "⏰ OK, I'll remind you {when} to book Rawdah in the Nusuk app. See /myrawdah."
        ),
        "rawdah_previsit_set": (
            "⏰ OK, saved your permit time: {when}. I'll remind you {offsets} before it. "
            "/myrawdah for details."
        ),
        "rawdah_previsit_too_soon": (
            "Your permit time ({when}) is too soon for a reminder before it. For a reminder at a "
            'specific time, say "remind me ...".'
        ),
        "rawdah_needs_time": (
            'Tell me the exact time, like "tomorrow 9am", "today 5pm", or "in 2 hours".'
        ),
        "rawdah_past": "That time has already passed ⏳ Give me a time in the future.",
        "rawdah_too_far": "That's too far ahead (max {days} days). Pick something sooner.",
        "rawdah_limit": "You have {n} reminders, the maximum. Delete one first with /myrawdah.",
        "rawdah_list_head": "🗓 Your reminders:",
        "rawdah_list_item": "{n}) {desc} — {when}",
        "rawdah_kind_restaurant": "🍽️ restaurant booking",
        "rawdah_list_empty": (
            'No Rawdah reminders right now. Send /rawdah for how to book, or "remind me ...".'
        ),
        "rawdah_kind_once": "reminder",
        "rawdah_kind_previsit": "before permit time",
        "btn_rawdah_cancel": "🗑 Delete",
        "rawdah_cancelled": "OK, I deleted that reminder.",
        "rawdah_cancel_notfound": "That reminder doesn't exist or is already done.",
        "rawdah_refuse_personal": (
            "🚫 Please don't send secret data here (password/OTP/passport/ID/visa). I never book "
            "and don't need any of it — book yourself in the Nusuk app. (I didn't save your "
            "message.)"
        ),
        "rawdah_due_once": "🔔 Reminder: book your Rawdah permit in the Nusuk app 🕌",
        "rawdah_due_previsit": "🔔 {lead} until your Rawdah visit 🕌 Get ready.",
        "flight_pick_origin": "From where? 🛫 Pick an airport or type it:",
        "flight_pick_destination": "To where? 🛬 Pick an airport or type it:",
        "flight_pick_date": "When? 📅",
        "flight_pick_pax": "How many passengers? 👤",
        "flight_type_origin": 'Type the departure city or airport (e.g. "Cairo" or CAI):',
        "flight_type_destination": 'Type the arrival city or airport (e.g. "Jeddah" or JED):',
        "flight_type_date": 'Type the date (e.g. "tomorrow" or 2026-12-15):',
        "flight_unknown_place": (
            "I didn't recognize that place. Type an IATA code (like CAI), a known city, or "
            "pick from the list."
        ),
        "flight_unknown_date": 'I didn\'t recognize that date. Try "tomorrow" or 2026-12-15.',
        "flight_date_past": "That date is in the past. Type a future date.",
        "flight_searching": "Searching flights {origin} → {dest} on {date}… ⏳",
        "flight_no_token": (
            "🔧 Flight search isn't enabled yet (no Duffel test token configured). "
            "Contact the owner."
        ),
        "flight_no_offers": (
            "No flights found for {origin} → {dest} on {date}. Try another date or airport."
        ),
        "flight_error": "Something went wrong while searching flights. Try again shortly.",
        "flight_results_head": "Flights {origin} → {dest} on {date} for {pax} (test mode):",
        "flight_offer": (
            "{n}. ✈️ {airline}\n   {dep_date} {dep_time} → {arr_time}  ({info})\n   💰 {price} {cur}"
        ),
        "flight_stops_direct": "direct",
        "flight_stops_n": "{n} stop(s)",
        "flight_dur_hm": "{h}h {m}m",
        "flight_pax_one": "1 passenger",
        "flight_pax_many": "{n} passengers",
        "flight_note_test": (
            "ℹ️ These are test prices/times from Duffel's test airline (ZZ), not real.\n"
            "Tap «Book» on any flight for a TEST booking (test mode, no real money)."
        ),
        "btn_flight_book": "✈️ Book {n}",
        "flight_book_review": (
            "🧾 Review your TEST booking:\n"
            "✈️ {airline}\n"
            "{origin} → {dest} — {dep_date} {dep_time} → {arr_time}\n"
            "({info})\n"
            "👤 Passengers: {pax}\n"
            "💰 {price} {cur}\n\n"
            "Passenger data: fixed test data (Test Traveller), not your real details.\n"
            "⚠️ This is a TEST order in test mode — no real money and not a real ticket.\n"
            "Confirm?"
        ),
        "btn_flight_confirm": "✅ Confirm test booking",
        "btn_flight_book_cancel": "✖️ Cancel",
        "flight_booking": "Placing the test booking… ⏳",
        "flight_booked": (
            "Test booking done ✅\n"
            "Booking reference (PNR): {ref}\n"
            "{origin} → {dest}\n"
            "ℹ️ A Duffel test-mode order — not a real ticket and nothing was paid."
        ),
        "flight_already_booked": "This flight is already booked for you ✅ Reference: {ref}",
        "flight_book_cancelled": (
            "OK, cancelled. The offers are still there if you change your mind."
        ),
        "flight_book_expired": "Those offers have expired ⏳ Search again with /flight.",
        "flight_offer_expired": (
            "This offer has expired on Duffel ⏳ Offers go stale fast — search again with "
            "/flight and book quickly."
        ),
        "flight_price_changed": (
            "The fare changed since you searched 💱 Search again with /flight to see the new price."
        ),
        "flight_order_invalid": (
            "There's a problem with the test-booking data on our side 😕 Please tell the owner "
            "(not your fault)."
        ),
        "flight_order_error": (
            "Duffel returned an error while booking 😕 Please try again shortly with /flight."
        ),
        "flight_cancelled": "OK, search cancelled. ✋",
        "btn_flight_type": "✏️ Type",
        "btn_flight_today": "Today",
        "btn_flight_tomorrow": "Tomorrow",
        "btn_flight_after": "Day after",
        "btn_flight_week": "Next week",
        "btn_flight_cancel": "✖️ Cancel",
        # --- Restaurant discovery (OpenStreetMap; discovery only, never books) ---
        "rest_word": "restaurants",
        "rest_prompt": (
            "Let's find restaurants 🍽️ Tell me what and where, e.g.:\n"
            '• "Italian restaurants in Dubai"\n'
            '• "seafood restaurants near me"\n'
            '• "restaurants in Cairo"'
        ),
        "rest_need_location": (
            "OK 📍 Share your location (📎 → Location) or type the city you want to search in."
        ),
        "rest_searching": "⏳ Searching restaurants… this may take a moment",
        "rest_geocode_fail": "I couldn't find that place on the map 🗺️ Try a clearer city name, "
        "or share your location.",
        "rest_busy": "The free server is busy right now 🙏 please try again in a minute.",
        "rest_unreachable": "I can't reach the restaurant service right now 🌐 "
        "Please try again shortly.",
        "rest_no_results": "No restaurants matched that. Try a bigger area nearby or another "
        "cuisine.",
        "rest_error": "Something went wrong searching restaurants. Try again shortly.",
        "rest_cancelled": "OK, I've stopped the restaurant search. Send /restaurants to search "
        "again.",
        "rest_cuisine_unavailable": (
            "That cuisine isn't a tag on the map, so here are all restaurants in the area:"
        ),
        "rest_q_menu": (
            "There's no legal data source for restaurant menus or prices, so I can't show them 🙏 "
            "Here's the restaurant and its map link — open it to check the menu yourself:"
        ),
        "rest_q_hours": (
            "I only show opening hours when someone added them to the map, and I can't confirm "
            '"open now". Open the restaurant\'s link to check:'
        ),
        "rest_q_unknown": (
            "That isn't in the map data I use. I can show name, cuisine, address, hours "
            "(if listed) and a map link only. Here are the restaurants again:"
        ),
        "rest_results_head": "Here are some restaurants 🍽️:",
        "rest_attribution": (
            "ℹ️ Data from OpenStreetMap — I only search; you book yourself. "
            "(Ratings aren't available from this source.)"
        ),
        "btn_rest_remind": "🔔 Remind me to book {n}",
        "rest_expired": "That list has expired ⏳ Search again with /restaurants.",
        "rest_rem_limit": "You have {n} reminders, the maximum. Delete one first with /myrawdah.",
        "rest_rem_when": (
            'OK 🔔 When should I remind you to book a table at "{name}"?\n'
            'Type a time, e.g. "tomorrow 8pm" or "today 6pm".'
        ),
        "rest_rem_needs_time": (
            'Tell me the exact time, like "tomorrow 8pm", "today 6pm", or "in 2 hours".'
        ),
        "rest_rem_past": "That time has already passed ⏳ Give me a time in the future.",
        "rest_rem_too_far": "That's too far ahead (max {days} days). Pick something sooner.",
        "rest_rem_set": '⏰ OK, I\'ll remind you to book "{name}" {when}. See /myrawdah.',
        "rest_rem_due": "🔔 Reminder: book a table 🍽️\n{note}",
    },
}


def t(lang: str, key: str, **kw) -> str:
    return T.get(lang, T["en"])[key].format(**kw)


def services_list(lang: str) -> str:
    return "\n".join(f"• {s.display(lang)}" for site in SITES.values() for s in site.services)


def fmt_date(d: date, lang: str) -> str:
    if lang == "ar":
        return f"{_WEEKDAYS_AR[d.weekday()]} {d.day}/{d.month}"
    return d.strftime("%a %d %b")


_CURRENCY_NAMES = {
    "ar": {"EGP": "جنيه", "SAR": "ريال", "USD": "دولار", "EUR": "يورو"},
    "en": {"EGP": "EGP", "SAR": "SAR", "USD": "USD", "EUR": "EUR"},
}


def fmt_money(amount: str, currency: str | None, lang: str) -> str:
    names = _CURRENCY_NAMES.get(lang, _CURRENCY_NAMES["en"])
    cur = names.get(currency or "", currency or "")
    num = amount[:-3] if amount.endswith(".00") else amount
    return f"{num} {cur}".strip()


def payment_question(amount: str | None, currency: str | None, lang: str) -> str:
    """Rendered only from parsed amount/currency — never from raw site text."""
    if not amount or not amount.replace(".", "", 1).isdigit():
        return t(lang, "payment_q_unknown")
    return t(lang, "payment_q", fee=fmt_money(amount, currency, lang))


def fmt_slot(start: datetime, lang: str) -> str:
    return f"{fmt_date(start.date(), lang)} — {start:%H:%M}"


def fmt_when(dt: datetime, lang: str) -> str:
    """A reminder's date+time, already converted to local wall-clock by the caller."""
    return fmt_slot(dt, lang)


def hours_text(hours: float, lang: str) -> str:
    """A short duration like '3 hours' / '٣ ساعات' for reminder lead times."""
    if hours < 1:
        minutes = round(hours * 60)
        return f"{minutes} دقيقة" if lang == "ar" else f"{minutes} min"
    h = int(hours) if float(hours).is_integer() else round(hours, 1)
    if lang == "ar":
        if h == 1:
            return "ساعة"
        if h == 2:
            return "ساعتين"
        if 3 <= h <= 10:
            return f"{h} ساعات"
        return f"{h} ساعة"
    return "1 hour" if h == 1 else f"{h} hours"


def join_and(parts: list[str], lang: str) -> str:
    return (" و" if lang == "ar" else " and ").join(parts)


def date_text(i: BookingIntent) -> str:
    lang = i.language
    if i.earliest and i.latest:
        if i.earliest == i.latest:
            return fmt_date(i.earliest, lang)
        sep = " لـ " if lang == "ar" else " to "
        pre = "من " if lang == "ar" else ""
        return pre + fmt_date(i.earliest, lang) + sep + fmt_date(i.latest, lang)
    if i.earliest:
        return ("من " if lang == "ar" else "from ") + fmt_date(i.earliest, lang)
    if i.latest:
        return ("قبل " if lang == "ar" else "before ") + fmt_date(i.latest, lang)
    return t(lang, "nearest")


def time_text(i: BookingIntent) -> str:
    if i.time_of_day == "any":
        return ""
    return _TIME_AR[i.time_of_day] if i.language == "ar" else i.time_of_day


def service_text(i: BookingIntent, lang: str | None = None) -> str:
    svc = find_service(i.service, i.site)
    return svc.display(lang or i.language) if svc else (i.service_text or "—")


def summary(i: BookingIntent) -> str:
    lang = i.language
    lines = [t(lang, "f_service", v=service_text(i)), t(lang, "f_date", v=date_text(i))]
    if i.time_of_day != "any":
        lines.append(t(lang, "f_time", v=time_text(i)))
    if i.monitor_if_none:
        lines.append(t(lang, "f_monitor"))
    return "\n".join(lines)
