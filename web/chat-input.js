"use strict";
const chatCopy = {
  ru: {
    question:"Вопрос по руководству", example:"Например, как проверить угол опережения впрыска?",
    ask:"Задать вопрос", dictate:"Продиктовать", stop:"Закончить запись", you:"Вы", mechanic:"Механик",
    hint:"Диктовка до 25 секунд. Текст можно исправить перед отправкой.", listening:"Идёт запись. Нажмите, чтобы закончить.",
    processing:"Распознаю речь…", ready:"Проверьте текст и отправьте вопрос.", denied:"Для диктовки разрешите доступ к микрофону или введите вопрос.",
    unsupported:"Микрофон недоступен в этом браузере. Введите вопрос с клавиатуры.", error:"Не удалось распознать речь. Повторите или введите вопрос.",
    original:"Русский оригинал", translation:"Перевод", conflict:"Расхождение в руководствах", progress:"Проверяю по руководству двигателя…"
  },
  uz: {
    question:"Qo'llanma bo'yicha savol", example:"Yoqilg'i purkashning ilgarilash burchagini qanday tekshirish kerak?",
    ask:"Savol berish", dictate:"Ovozli kiritish", stop:"Yozishni tugatish", you:"Siz", mechanic:"Mexanik",
    hint:"25 soniyagacha gapiring. Yuborishdan oldin matnni tahrirlashingiz mumkin.", listening:"Ovoz yozilmoqda. Tugatish uchun tugmani bosing.",
    processing:"Nutq matnga aylantirilmoqda…", ready:"Matnni tekshiring va savolni yuboring.", denied:"Mikrofonga ruxsat bering yoki savolni yozing.",
    unsupported:"O'zbekcha savolni klaviaturada yozing. Ovozli kiritish rus tilida ishlaydi.", error:"Nutqni tanib bo'lmadi. Takrorlang yoki savolni yozing.",
    original:"Ruscha asl matn", translation:"Tarjima", conflict:"Qo'llanmalarda tafovut bor", progress:"Dvigatel qo'llanmasini tekshiryapman…"
  },
  hi: {
    question:"पुस्तिका से सवाल", example:"ईंधन इंजेक्शन का अग्रिम कोण कैसे जाँचें?",
    ask:"सवाल पूछें", dictate:"बोलकर लिखें", stop:"रिकॉर्डिंग रोकें", you:"आप", mechanic:"मैकेनिक",
    hint:"25 सेकंड तक बोलें। भेजने से पहले आप पाठ बदल सकते हैं।", listening:"रिकॉर्डिंग जारी है। रोकने के लिए बटन दबाएँ।",
    processing:"आवाज़ को पाठ में बदला जा रहा है…", ready:"पाठ जाँचें और सवाल भेजें।", denied:"माइक्रोफ़ोन की अनुमति दें या सवाल लिखें।",
    unsupported:"हिन्दी में सवाल टाइप करें। बोलकर लिखने की सुविधा रूसी में उपलब्ध है।", error:"आवाज़ पहचानने में समस्या हुई। दोबारा बोलें या सवाल लिखें।",
    original:"रूसी मूल पाठ", translation:"अनुवाद", conflict:"पुस्तिकाओं में अंतर", progress:"इंजन की पुस्तिका जाँची जा रही है…"
  }
};

function setupChatInput(refresh) {
  const lang = document.getElementById("chatLang");
  const mic = document.getElementById("dictate");
  const status = document.getElementById("voiceState");
  const field = document.getElementById("question");
  const capable = Boolean(navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
  let revision = 0, active = null, controller = null, phase = "idle";
  try {const saved = localStorage.getItem("chatLanguage"); if (Object.hasOwn(chatCopy, saved)) lang.value = saved;} catch {}
  const copy = () => chatCopy[lang.value];
  function release(recording) {
    if (!recording) return;
    clearTimeout(recording.timer);
    recording.recorder.onstop = null;
    if (recording.recorder.state !== "inactive") recording.recorder.stop();
    recording.stream.getTracks().forEach(track => track.stop());
  }
  function reset() {
    revision++;
    release(active); active = null;
    controller?.abort(); controller = null;
    phase = "idle";
    mic.setAttribute("aria-pressed", "false"); mic.textContent = copy().dictate;
    field.readOnly = false;
    status.textContent = capable && lang.value === "ru" ? copy().hint : copy().unsupported;
  }
  function labels() {
    const words = copy();
    for (const id of ["ask", "questionLabel", "dictate", "voiceState", "question"]) document.getElementById(id).lang = lang.value;
    document.getElementById("questionLabel").textContent = words.question;
    document.getElementById("ask").textContent = words.ask;
    field.placeholder = words.example;
    const prompts = {
      ru:["Покажи историю проверок","Можно ли перегнать машину?"],
      uz:["Diagnostikani boshlang","Tekshiruvlar tarixini ko'rsating","Mashinani bazaga haydab borsam bo'ladimi?"],
      hi:["जाँच शुरू करें","पिछली जाँच दिखाएँ","क्या मैं गाड़ी चलाकर वापस जा सकता हूँ?"]
    };
    const suggestions=document.getElementById("prompts");
    suggestions.replaceChildren();
    for(const phrase of prompts[lang.value]){
      const button=document.createElement("button");
      button.type="button";button.textContent=phrase;button.lang=lang.value;
      button.onclick=()=>{field.value=phrase;field.focus();};
      suggestions.append(button);
    }
    reset();
  }
  lang.onchange = () => {
    labels();
    try {localStorage.setItem("chatLanguage", lang.value);} catch {}
    refresh();
  };
  mic.onclick = async () => {
    if (phase === "recording") {if (active.recorder.state === "recording") active.recorder.stop(); return;}
    if (phase !== "idle" || !capable) return;
    const rev = ++revision, language = lang.value, words = copy();
    let stream;
    phase = "permission"; refresh();
    try {
      stream = await navigator.mediaDevices.getUserMedia({audio:true});
      if (rev !== revision) {stream.getTracks().forEach(track => track.stop()); return;}
      const type = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus"].find(t => MediaRecorder.isTypeSupported(t));
      if (!type) throw new Error("format");
      const recorder = new MediaRecorder(stream, {mimeType:type});
      const chunks = [];
      recorder.ondataavailable = event => {if (event.data.size) chunks.push(event.data);};
      active = {stream, recorder};
      recorder.onstop = async () => {
        if (rev !== revision) return;
        release(active); active = null; phase = "processing";
        mic.textContent = words.dictate; mic.setAttribute("aria-pressed", "false");
        status.textContent = words.processing; refresh();
        controller = new AbortController();
        try {
          const audio = new Blob(chunks, {type});
          const response = await fetch("/api/transcribe?language="+language, {method:"POST", body:audio, signal:controller.signal});
          if (!response.ok) throw new Error("transcription");
          const result = await response.json();
          if (rev !== revision) return;
          const combined = [field.value.trim(), result.text].filter(Boolean).join(" ");
          if (!result.text || combined.length > field.maxLength) throw new Error("length");
          field.value = combined; status.textContent = words.ready; field.focus();
        } catch {if (rev === revision) status.textContent = words.error;}
        finally {if (rev === revision) {phase = "idle"; controller = null; field.readOnly = false; refresh();}}
      };
      recorder.onerror = () => {if (rev === revision) {reset(); status.textContent = words.error; refresh();}};
      recorder.start();
      active.timer = setTimeout(() => {if (recorder.state === "recording") recorder.stop();}, 25000);
      phase = "recording"; field.readOnly = true; mic.textContent = words.stop;
      mic.setAttribute("aria-pressed", "true"); status.textContent = words.listening; refresh();
    } catch (error) {
      stream?.getTracks().forEach(track => track.stop());
      if (rev === revision) {reset(); status.textContent = error.name === "NotAllowedError" ? words.denied : words.unsupported; refresh();}
    }
  };
  labels();
  window.addEventListener("pagehide", reset);
  return {
    reset, copy, language: () => lang.value,
    update(blocked) {
      mic.hidden = lang.value !== "ru";
      mic.disabled = blocked || !capable || mic.hidden || ["permission","processing"].includes(phase);
      document.getElementById("ask").disabled = blocked || phase !== "idle";
      document.getElementById("prompts").disabled = blocked || phase !== "idle";
      lang.disabled = blocked;
    }
  };
}
