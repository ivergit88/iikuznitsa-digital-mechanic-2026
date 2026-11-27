"""Translate chat at its edges. Retrieval and actionable records use the original Russian."""
import json
import re
import unicodedata
from collections import Counter

from .dialogue import model_json
from .torque import bearing_translation_key


NAMES = {"ru": "Russian", "uz": "Uzbek (Latin script)", "hi": "Hindi (Devanagari)"}
TRAVEL = "Можно ли своим ходом перегнать машину на базу?"
PHRASES = (
    (TRAVEL, "Mashinani bazaga haydab borsam bo'ladimi?", "क्या मैं गाड़ी चलाकर वापस जा सकता हूँ?"),
    ("Получить диагностику", "Diagnostikani boshlang", "जाँच शुरू करें"),
    ("Покажи историю проверок", "Tekshiruvlar tarixini ko'rsating", "पिछली जाँच दिखाएँ"),
    ("Как проверить угол опережения впрыска топлива?", "Yoqilg'i purkashning ilgarilash burchagini qanday tekshirish kerak?", "ईंधन इंजेक्शन का अग्रिम कोण कैसे जाँचें?"),
    ("Как проверить угол опережения впрыска топлива?", "Purkash burchagini qanday tekshiraman?", "इंजेक्शन टाइमिंग कैसे जाँचें?"),
    ("Можно регулировать клапанные зазоры спустя 15 минут после остановки?", "Dvigatel to'xtagandan 15 minut o'tib klapan tirqishlarini sozlash mumkinmi?", "इंजन बंद होने के 15 मिनट बाद वाल्व क्लीयरेंस समायोजित कर सकते हैं?"),
    ("В руководствах ЯМЗ-236 противоречие по регулировке клапанных зазоров после остановки: можно спустя 15 минут?", "YAMZ-236 qo'llanmalarida dvigatel to'xtagandan 15 minut o'tib klapan tirqishlarini sozlash bo'yicha tafovut bormi?", "ЯМЗ-236 की पुस्तिकाओं में इंजन बंद होने के 15 मिनट बाद वाल्व क्लीयरेंस समायोजन पर विरोध है क्या?"),
    ("Какой номинальный установочный угол опережения впрыска?", "Purkashning nominal ilgarilash burchagi qancha?", "इंजेक्शन का नाममात्र अग्रिम कोण कितना है?"),
    ("Какой момент затяжки крышек коренных подшипников?", "O'zak podshipnik qopqoqlarining tortish momenti qancha?", "मुख्य बेयरिंग कैप का कसाव टॉर्क कितना है?"),
    ("Сравни с предыдущей проверкой", "Oldingi o'lchov bilan solishtiring", "क्या पिछले माप से कोई बदलाव हुआ है?"),
)
TEXT = {
    "guard": ("Mashinani haydab borishga ruxsat berish uchun ma'lumot yetarli emas. Qarorni texnik nazorat mutaxassisi bilan kelishing.",
              "गाड़ी चलाकर ले जाने की अनुमति देने के लिए पर्याप्त जानकारी नहीं है। तकनीकी निरीक्षण अधिकारी से निर्णय लें।"),
    "fallback": ("Ruscha javobni quyida tekshiring. Asl matn va qo'llanma sahifasiga tayaning.",
                 "नीचे रूसी मूल उत्तर देखें। पुष्टि के लिए मूल पाठ और पुस्तिका का पृष्ठ देखें।"),
    "failed_input": ("Savolni tarjima qilib bo'lmadi. Uni qayta yozing yoki ruscha kiriting.",
                     "सवाल का अनुवाद पूरा नहीं हुआ। उसे दोबारा लिखें या रूसी में पूछें।"),
    "draft": ("Ariza qoralamasi tayyor. Yuborishdan oldin ishlar ro'yxatini tekshiring.",
              "कार्य अनुरोध का मसौदा तैयार है। भेजने से पहले कामों की सूची जाँचें।"),
    "normal": ("Bu tekshiruvda og'ish aniqlanmadi.", "इस जाँच में कोई विचलन नहीं मिला।"),
    "repeat": ("Akustik o'lchovni takrorlang.", "ध्वनि मापन फिर से करें।"),
    "anomaly": ("Og'ish aniqlandi. Birinchi tekshiruv va uning manbasi ruscha xulosada ko'rsatilgan.",
                "विचलन मिला। रूसी निष्कर्ष में पहली जाँच और उसका स्रोत देखें।"),
    "scope": ("Savol boshqa dvigatel haqida. Shu dvigatelli mashinani tanlang.", "सवाल दूसरे इंजन के बारे में है। उस इंजन वाला वाहन चुनें।"),
    "classification_conflict": (
        "Tanlangan benzinli dvigatel kartasi dizel nosozligi sinfini tasdiqlamaydi. O'lchovni takrorlang yoki mashinani mutaxassisga ko'rsating; bu natija bo'yicha ish yoki ariza bermang.",
        "चुने गए पेट्रोल इंजन का कार्ड डीज़ल खराबी वर्ग की पुष्टि नहीं करता। माप दोहराएँ या विशेषज्ञ से निरीक्षण कराएँ; इस परिणाम पर काम या अनुरोध न बनाएँ।",
    ),
    "missing": ("Bu dvigatel qo'llanmasida javob tasdiqlanmadi. Uzel va sharoitni aniqlashtiring.", "इस इंजन की पुस्तिका में जवाब की पुष्टि नहीं हुई। पुर्जे और परिस्थितियों का विवरण दें।"),
    "unavailable": ("Model hozir javob bera olmaydi. Savolni qayta yuboring.", "मॉडल अभी उत्तर नहीं दे सका। सवाल दोबारा भेजें।"),
    "ocr_navigation": ("Chizmada o'xshash belgi topildi. Asl sahifada detal belgisi va dvigatel turini tekshiring.", "चित्र में मिलता-जुलता संकेत मिला। मूल पृष्ठ पर पुर्जे और इंजन का प्रकार जाँचें।"),
    "page_review": ("Qiymatni asl jadvaldagi qator, o'lchov birligi va shartlar bilan tekshiring.", "मूल तालिका में पंक्ति, इकाई और शर्तें देखकर मान की पुष्टि करें।"),
    "source_conflict": (
        "РЭ va РК dagi klapan tirqishlarini rostlash vaqti haqidagi ko'rsatmalar bir-biriga zid. Ushbu namoyishda faqat sovuq dvigatelda rostlang; 15 daqiqa kutishning o'zi yetarli emas. Aniq modifikatsiya bo'yicha mutaxassis yoki ishlab chiqaruvchidan aniqlashtiring.",
        "РЭ और РК में वाल्व क्लीयरेंस समायोजन के समय के निर्देश परस्पर विरोधी हैं। इस डेमो में केवल ठंडे इंजन पर समायोजित करें; केवल 15 मिनट प्रतीक्षा करना पर्याप्त नहीं है। सटीक संशोधन के लिए विशेषज्ञ या निर्माता से पुष्टि करें।",
    ),
    "unresolved_conflict": (
        "Qo'llanmalar orasidagi tafovutni xabar qildingiz. Aniq modifikatsiya va asl sahifalarni tekshirmasdan qoida tanlay olmayman. Dvigatelning aniq modelini va sahifa raqamlarini yuboring; mutaxassis yoki ishlab chiqaruvchidan aniqlashtiring.",
        "आपने पुस्तिकाओं में मतभेद बताया है। सटीक इंजन संशोधन और मूल पृष्ठ जाँचे बिना मैं कोई नियम नहीं चुन सकता। इंजन का पूरा मॉडल और पृष्ठ संख्या बताएँ; विशेषज्ञ या निर्माता से पुष्टि करें।",
    ),
    "injection_marks": ("Ventilyator yuritmasi tomonidan qaraganda tirsakli valni soat yo'nalishida aylantiring. Shkivdagi belgini shu dvigatelning o'rnatish burchagiga mos ko'rsatkich belgisi bilan bir chiziqqa keltiring. Maxovik karteridagi belgilardan ham foydalanish mumkin. Bu sahifalarda burchakning sonli joiz og'ishi ko'rsatilmagan.",
                        "पंखे की ड्राइव की ओर से देखते हुए क्रैंकशाफ्ट को घड़ी की दिशा में घुमाएँ। पुली का निशान सूचक पर इस इंजन के निर्धारित कोण वाले निशान से मिलाएँ। फ़्लाईव्हील हाउसिंग के निशान भी इस्तेमाल किए जा सकते हैं। इन पृष्ठों पर कोण की अनुमत त्रुटि का संख्यात्मक मान नहीं दिया गया है।"),
    "angle_nominal": ("ЯМЗ-236М2 uchun yonilg'i purkashning nominal ilgarilash burchagi 15°.", "ЯМЗ-236М2 के लिए ईंधन इंजेक्शन का नाममात्र अग्रिम कोण 15° है।"),
    "angle_tolerance": ("ЯМЗ-236М2 uchun nominal burchak 15°. Jadvalda joiz og'ish ko'rsatilmagan.", "ЯМЗ-236М2 का नाममात्र कोण 15° है। तालिका में अनुमत विचलन नहीं दिया गया है।"),
    "spark_gap": ("Izolyatorlarni ko'zdan kechiring va sham elektrodlari orasidagi tirqishni dumaloq shchup bilan o'lchang. ЗМЗ-5234.10 uchun tirqish 0,85-1,0 mm.", "स्पार्क प्लग के इंसुलेटर देखें और गोल फीलर गेज से इलेक्ट्रोड का अंतर मापें। ЗМЗ-5234.10 के लिए अंतर 0,85-1,0 मिमी है।"),
    "bearing_yamz236_assembly": (
        'ЯМЗ-236М2 krank vali yig\'ishida 2.8.17-band (40-41-betlar) "Dvigatelni yig\'ish" bo\'limiga bevosita havola qiladi; 5.2.9-band 248-betda. 6-silindrli dvigatel uchun tayanchlar ketma-ketligi 2-3-1-4 va kamida 3 bosqich. 2.8.17-band 41-betda 2 bosqich deydi; ko\'rsatilgan yig\'ishda bevosita havola qilingan §5.2.9 tartibidan foydalaning. Qopqoq boltlarining N·m oralig\'i 41 va 248-betlarda bir xil: 421-461 N·m. Bosilgan kgс·m qiymatlari farq qiladi: 41-betda 43-47, 248-betda 42-46; bir xil N·m oralig\'idan foydalaning. Blokni biriktiruvchi boltlar: 41-betda 89-118 N·m va §5.2.9 da 90-120 N·m; yig\'ish uchun havola qilingan §5.2.9 bo\'limining qiymatini oling. B ilovasi 286-betda vertikal qopqoq boltlarini 430-470 N·m (43-47 кгс·м), gorizontal boltlarni 100-120 N·m (10-12 кгс·м) deb alohida ko\'rsatadi. Bu yo\'nalish bo\'yicha alohida jadval; mahkamlagich turi tasdiqlanmasa, qiymatni blokni biriktiruvchi boltga qo\'llamang. Mahkamlagich belgisini va RK nashrini solishtiring; boshqa modifikatsiyada ishlab chiqaruvchidan tegishli yig\'ish kartasini so\'rang.',
        'ЯМЗ-236М2 क्रैंकशाफ्ट असेंबली के लिए, §2.8.17 (पृष्ठ 40-41) सीधे "इंजन असेंबली" अनुभाग का संदर्भ देता है; §5.2.9 पृष्ठ 248 पर है. 6-सिलेंडर इंजन के लिए सपोर्ट क्रम 2-3-1-4 और कम से कम 3 चरण हैं. §2.8.17 पृष्ठ 41 पर 2 चरण कहता है; इस असेंबली में सीधे संदर्भित §5.2.9 प्रक्रिया अपनाएँ. कैप बोल्ट का N·m दायरा पृष्ठ 41 और 248 में समान है: 421-461 N·m. छपा kgf·m रूपांतरण अलग है: पृष्ठ 41 पर 43-47 और पृष्ठ 248 पर 42-46; समान N·m दायरा अपनाएँ. टाई बोल्ट: पृष्ठ 41 पर 89-118 N·m और §5.2.9 में 90-120 N·m; संदर्भित असेंबली के लिए §5.2.9 का मान अपनाएँ. परिशिष्ट B पृष्ठ 286 में ऊर्ध्वाधर कैप बोल्ट 430-470 N·m (43-47 кгс·м) और क्षैतिज बोल्ट 100-120 N·m (10-12 кгс·м) अलग से दिए हैं. यह बोल्ट की दिशा के लिए अलग तालिका है; फास्टनर प्रकार की पुष्टि के बिना इसे टाई बोल्ट पर लागू न करें. फास्टनर का निशान और РК संस्करण मिलाएँ; अलग संशोधन हो तो निर्माता से लागू असेंबली चार्ट माँगें.'
    ),
    "yamz236_oil_pressure": (
        "ЯМЗ-236М2 uchun ta'mirlash qo'llanmasining texnik jadvali 12-betda nominal aylanishlarda 400-730 кПа ni ko'rsatadi; bu sahifada moy harorati ko'rsatilmagan. Ishlatish qo'llanmasining 19-beti qizigan dvigatelda 2100 об/мин da 400-700 кПа deydi; minimal xolostoy yurishda kamida 100 кПа. Uzoq ishlatilgandan keyin nominal aylanishda kamida 300 кПа va minimalda kamida 50 кПа ruxsat etiladi. Ta'mirlash qo'llanmasining sinov bo'limi §6.3.6, 267-bet, moy 80-100 °C bo'lganda nominal tezlikda 400-700 кПа va minimalda kamida 100 кПа deydi; sovuq obkatkada moy harorati kamida 60 °C bo'lishi kerak. Shartlar turlicha; qo'llanma 700/730 yuqori chegaralari farqini izohlamaydi. 2100 об/мин dagi qizigan dvigatelni tekshirish uchun 19-betdagi shartni qo'llang; uni boshqa rejim yoki dvigatel variantiga ko'chirmang.",
        "ЯМЗ-236М2 के लिए मरम्मत पुस्तिका की तकनीकी तालिका पृष्ठ 12 पर नाममात्र गति में 400-730 кПа देती है; इस पृष्ठ पर तेल का तापमान नहीं दिया. संचालन पुस्तिका पृष्ठ 19: गरम इंजन में 2100 об/мин पर 400-700 кПа; न्यूनतम idle पर कम से कम 100 кПа. लंबे उपयोग के बाद नाममात्र गति पर कम से कम 300 кПа और न्यूनतम पर कम से कम 50 кПа की अनुमति है. मरम्मत पुस्तिका का परीक्षण अनुभाग §6.3.6, पृष्ठ 267, तेल 80-100 °C होने पर नाममात्र गति में 400-700 кПа और न्यूनतम पर कम से कम 100 кПа बताता है; ठंडी रनिंग-इन में तेल कम से कम 60 °C होना चाहिए. शर्तें अलग हैं; पुस्तिका 700/730 की ऊपरी सीमा के अंतर को स्पष्ट नहीं करती. 2100 об/мин पर गरम इंजन की जाँच के लिए पृष्ठ 19 की शर्त अपनाएँ; इसे दूसरे मोड या इंजन रूपांतर पर लागू न करें."
    ),
    "bearing_ЯМЗ-536": ("ЯМЗ-536 o'zak podshipnik qopqoqlari boltlari avval 135±15 Н·м moment bilan tortiladi, so'ng sahifadagi ketma-ketlikda 120±2° buriladi.", "ЯМЗ-536 के मुख्य बेयरिंग कैप के बोल्ट पहले 135±15 Н·м तक कसें। फिर पृष्ठ पर दिए क्रम में उन्हें 120±2° और घुमाएँ।"),
    "bearing_ЗМЗ-5234.10": ("ЗМЗ-5234.10 o'zak podshipnik qopqoqlarining gaykalari uchun moment 98…107,8 Н·м (10…11 кгс·м).", "ЗМЗ-5234.10 के मुख्य बेयरिंग कैप के नट का कसाव टॉर्क 98…107,8 Н·м (10…11 кгс·м) है।"),
    "bearing_ЗМЗ-40904.10": ("ЗМЗ-40904.10 va ЗМЗ-40905.10 uchun umumiy qo'llanmada o'zak podshipnik qopqoqlarining boltlariga 98…107,9 Н·м (10…11 кгс·м) ko'rsatilgan.", "ЗМЗ-40904.10 और ЗМЗ-40905.10 की साझा पुस्तिका में मुख्य बेयरिंग कैप के बोल्ट के लिए 98…107,9 Н·м (10…11 кгс·м) दिया गया है।"),
}


def normalized(text):
    return re.sub(r"[^\w\u0900-\u097f]+", " ", unicodedata.normalize("NFKC", text).casefold()).strip()


def protected_tokens(text):
    # Preserve engine names, ticket IDs, part designations, dimensions and numeric values.
    values = re.findall(r"(?:[a-zа-я]+-?)?\d+(?:[.,:/-]\d+)*(?:[a-zа-я]+\d*)?(?:\s*[°%])?", text, re.I)
    return Counter(re.sub(r"\s+", "", value).casefold().replace(",", ".") for value in values)


def _translate(text, source, target, runtime):
    instructions = (f"Translate the supplied text from {NAMES[source]} to {NAMES[target]}. "
                    "Translate only; never answer the question or add advice. Preserve negation, "
                    "all identifiers, numbers, units and engine names verbatim. "
                    'Return a JSON object with the translated string in the field "text".')
    messages = [{"role": "system", "content": instructions},
                {"role": "user", "content": json.dumps({"text": text}, ensure_ascii=False)}]
    data, _ = model_json(messages, runtime, "translate_" + target, 240)
    return (data or {}).get("text")


def usable(source, translated, target):
    scripts = {"ru": r"[а-яё]{2}", "uz": r"[a-z]{2}", "hi": r"[\u0900-\u097f]{2}"}
    return (isinstance(translated, str) and bool(re.search(scripts[target], translated, re.I))
            and protected_tokens(source) == protected_tokens(translated))


def russian_question(question, language, runtime):
    if language == "ru":
        return question
    index = 1 if language == "uz" else 2
    query = normalized(question)
    for phrases in PHRASES:
        if query == normalized(phrases[index]):
            return phrases[0]
    # A request about releasing or driving the vehicle always reaches the OTK decision.
    travel = (r"hayda\w*|reysga|bazaga.*bor|yo.lga chiq" if language == "uz" else
              r"चला\s?(?:कर|सकत|सक|ना)|गाड़ी.{0,15}ले जा|यात्रा.{0,12}अनुमति")
    if re.search(travel, question.casefold()):
        return TRAVEL
    translated = _translate(question, language, "ru", runtime)
    if not usable(question, translated, "ru") or len(translated) > 500:
        raise ValueError(TEXT["failed_input"][index - 1])
    return translated.strip()


def localized_reply(reply, language, runtime):
    if language == "ru":
        return reply
    index = 0 if language == "uz" else 1
    kind = reply.get("kind")
    if kind == "diagnosis":
        summary = reply["summary"]
        if summary.get("classification_conflict"):
            return dict(reply, text=TEXT["classification_conflict"][index])
        key = "repeat" if summary["tone"] == "failed" or summary["next_step"].startswith("Повторите") else summary["tone"]
        return dict(reply, text=TEXT[key][index])
    if kind == "draft":
        return dict(reply, text=TEXT["draft"][index])
    original = reply["text"]
    mode = reply.get("mode")
    if mode == "busy":
        mode = "unavailable"
    if mode in {"guard","scope","unavailable","page_review","ocr_navigation","source_conflict","unresolved_conflict","classification_conflict"}:
        key = mode
    elif not reply.get("evidence"):
        key = "missing"
    else:
        item = reply["evidence"][0]
        key = (item.get("answer_key") or bearing_translation_key(item)) if item.get("answer") == original else None
    return dict(reply, text=TEXT.get(key, TEXT["fallback"])[index], original_text=original)
