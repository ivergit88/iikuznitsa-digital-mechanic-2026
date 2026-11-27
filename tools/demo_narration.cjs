"use strict";

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {spawnSync} = require("node:child_process");

const ROOT = path.resolve(__dirname, "..");
const PREVIEW_PAUSE_MS = 400;
const NARRATION_TARGET_SECONDS = 27;

const CUES = [
  ["s1", "Возможен ранний впрыск топлива."],
  ["inspection", "Метки не совпали. Сохраняю результат."],
  ["answer", "В руководстве это страница двести пятьдесят семь."],
  ["priorityHigh", "Подтверждаю работу до выпуска в рейс."],
  ["receipt", "Вижу номер заявки."],
  ["travelGuard", "Перегон нужно согласовать с техническим контролем."],
  ["s3", "Запись с помехами нужно повторить."],
  ["mismatch", "Класс неисправности не подходит двигателю. Заявка заблокирована."],
];

function parseWav(wav, file) {
  if (wav.toString("ascii", 0, 4) !== "RIFF" || wav.toString("ascii", 8, 12) !== "WAVE") {
    throw new Error(`Invalid narration WAV: ${file}`);
  }

  let offset = 12;
  let format;
  let channels;
  let sampleRate;
  let bits;
  let data;
  while (offset + 8 <= wav.length) {
    const name = wav.toString("ascii", offset, offset + 4);
    const size = wav.readUInt32LE(offset + 4);
    const body = offset + 8;
    if (body + size > wav.length) throw new Error(`Truncated narration WAV: ${file}`);
    if (name === "fmt ") {
      format = wav.readUInt16LE(body);
      channels = wav.readUInt16LE(body + 2);
      sampleRate = wav.readUInt32LE(body + 4);
      bits = wav.readUInt16LE(body + 14);
    }
    if (name === "data") {
      data = wav.subarray(body, body + size);
      break;
    }
    offset = body + size + (size % 2);
  }

  if (format !== 1 || channels !== 1 || bits !== 16 || !sampleRate || !data || data.length % 2) {
    throw new Error(`Expected mono 16-bit PCM WAV, got format=${format}, channels=${channels}, bits=${bits}`);
  }
  return {sampleRate, data, sampleCount: data.length / 2};
}

function writePreviewWav(clips, destination, sampleRate) {
  const gap = Buffer.alloc(Math.round(sampleRate * PREVIEW_PAUSE_MS / 1000) * 2);
  const chunks = [];
  clips.forEach((clip, index) => {
    chunks.push(clip.data);
    if (index < clips.length - 1) chunks.push(gap);
  });
  const pcm = Buffer.concat(chunks);
  const header = Buffer.alloc(44);
  header.write("RIFF", 0, "ascii");
  header.writeUInt32LE(36 + pcm.length, 4);
  header.write("WAVE", 8, "ascii");
  header.write("fmt ", 12, "ascii");
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20);
  header.writeUInt16LE(1, 22);
  header.writeUInt32LE(sampleRate, 24);
  header.writeUInt32LE(sampleRate * 2, 28);
  header.writeUInt16LE(2, 32);
  header.writeUInt16LE(16, 34);
  header.write("data", 36, "ascii");
  header.writeUInt32LE(pcm.length, 40);
  fs.writeFileSync(destination, Buffer.concat([header, pcm]));
  return +(pcm.length / (sampleRate * 2)).toFixed(2);
}

function synthesize({outputDir, piperExe = process.env.PIPER_EXE || "piper",
  piperModel = process.env.PIPER_MODEL, piperConfig = process.env.PIPER_CONFIG} = {}) {
  if (!outputDir) throw new Error("An output directory is required for the narration WAVs.");
  if (!piperModel) throw new Error("Set PIPER_MODEL to a local Russian Piper voice model.");

  const destination = path.resolve(outputDir);
  fs.mkdirSync(destination, {recursive: true});
  const config = piperConfig || `${piperModel}.json`;
  const temporaryDir = fs.mkdtempSync(path.join(os.tmpdir(), "demo-narration-"));
  const clips = [];
  try {
    for (const [key, text] of CUES) {
      const input = path.join(temporaryDir, `${key}.txt`);
      const file = path.join(destination, `voice-${key}.wav`);
      fs.writeFileSync(input, `${text}\n`, "utf8");
      const result = spawnSync(piperExe, ["--model", piperModel, "--config", config,
        "--input_file", input, "--output_file", file, "--length-scale", "1.05",
        "--sentence-silence", "0.24"], {encoding: "utf8", timeout: 30000});
      if (result.error || result.status !== 0) {
        throw new Error(`Piper failed for ${key}: ${result.error?.message || result.stderr || result.stdout}`);
      }
      const wav = parseWav(fs.readFileSync(file), file);
      const duration = wav.sampleCount / wav.sampleRate;
      if (duration <= 0.1) throw new Error(`Piper produced an empty narration cue: ${key}`);
      clips.push({key, text, file, sampleRate: wav.sampleRate, sampleCount: wav.sampleCount,
        durationSeconds: +duration.toFixed(2), data: wav.data});
    }
  } finally {
    fs.rmSync(temporaryDir, {recursive: true, force: true});
  }

  const rates = new Set(clips.map(clip => clip.sampleRate));
  if (rates.size !== 1) throw new Error("Piper narration sample rates do not match.");
  const sampleRate = clips[0].sampleRate;
  const totalSpeechSeconds = +clips.reduce((total, clip) => total + clip.durationSeconds, 0).toFixed(2);
  const previewFile = path.join(destination, "narration-preview.wav");
  const previewSeconds = writePreviewWav(clips, previewFile, sampleRate);
  const plan = {
    sampleRate,
    totalSpeechSeconds,
    previewSeconds,
    targetSeconds: NARRATION_TARGET_SECONDS,
    withinTarget: totalSpeechSeconds <= NARRATION_TARGET_SECONDS,
    previewFile,
    clips: clips.map(({data, ...clip}) => clip),
  };
  fs.writeFileSync(path.join(destination, "narration-plan.json"), `${JSON.stringify(plan, null, 2)}\n`, "utf8");
  return {clips: clips.map(({data, ...clip}) => clip), plan};
}

function runPreflight(outputDir) {
  const directory = outputDir || process.env.DEMO_NARRATION_OUTPUT_DIR ||
    path.join(ROOT, "var", "demo-narration-preflight");
  const result = synthesize({outputDir: directory});
  console.log(JSON.stringify(result.plan, null, 2));
  if (!result.plan.withinTarget) {
    console.warn(`Narration exceeds the ${NARRATION_TARGET_SECONDS}s target; shorten cues before recording.`);
  }
}

if (require.main === module) {
  const [mode, outputDir] = process.argv.slice(2);
  if (mode !== "--preflight") {
    console.error("Usage: node tools/demo_narration.cjs --preflight [output-dir]");
    process.exitCode = 2;
  } else {
    try { runPreflight(outputDir); }
    catch (error) {
      console.error(error.stack || error);
      process.exitCode = 1;
    }
  }
}

module.exports = {CUES, NARRATION_TARGET_SECONDS, parseWav, synthesize};
