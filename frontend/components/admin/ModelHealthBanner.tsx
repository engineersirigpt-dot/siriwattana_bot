"use client";

import { useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { api } from "@/lib/api";

// Mirrors backend model_lifecycle.health(). Shown on the admin page only when an
// OpenAI model in use is gone or shuts down soon (2026-12-16: gpt-5 was shut
// down and photo questions failed for days before anyone noticed).
type ModelRow = {
  model: string;
  uses: string[];
  envs: string[];
  shutdown: string | null;
  replacement: string | null;
  days_left: number | null;
  gone: boolean;
  fallback: string | null;
  level: "gone" | "past" | "soon" | "ok";
};

type Health = { today: string; warn_days: number; alerts: ModelRow[] };

function thaiDate(iso: string): string {
  const d = new Date(`${iso}T00:00:00`);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleDateString("th-TH", { day: "numeric", month: "short", year: "numeric" });
}

function line(r: ModelRow): string {
  if (r.level === "gone")
    return r.fallback
      ? `OpenAI ปิดแล้ว ระบบกำลังใช้ ${r.fallback} แทนชั่วคราว`
      : "OpenAI ปิดแล้ว และไม่มีตัวสำรองเหลือ งานนี้ใช้ไม่ได้";
  if (r.level === "past") return `ครบวันปิด ${thaiDate(r.shutdown!)} แล้ว`;
  return `จะปิด ${thaiDate(r.shutdown!)} (อีก ${r.days_left} วัน)`;
}

export function ModelHealthBanner() {
  const [health, setHealth] = useState<Health | null>(null);

  useEffect(() => {
    api<Health>("/admin/model-health")
      .then(setHealth)
      .catch(() => setHealth(null));
  }, []);

  if (!health || health.alerts.length === 0) return null;
  const urgent = health.alerts.some((r) => r.level !== "soon");

  return (
    <div
      role="alert"
      className={`mb-6 flex items-start gap-3 rounded-2xl border p-4 text-sm ${
        urgent
          ? "border-red-200 bg-red-50 text-red-800 dark:border-red-900 dark:bg-red-900/30 dark:text-red-200"
          : "border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-900/30 dark:text-amber-200"
      }`}
    >
      <AlertTriangle size={20} className="mt-0.5 shrink-0" />
      <div className="min-w-0">
        <p className="font-medium">
          {urgent ? "มีโมเดล AI ที่ OpenAI ปิดแล้ว" : `มีโมเดล AI ที่ OpenAI จะปิดภายใน ${health.warn_days} วัน`}
        </p>
        <ul className="mt-2 space-y-1.5">
          {health.alerts.map((r) => (
            <li key={r.model}>
              <span className="font-medium">{r.model}</span>: {line(r)}
              <span className="block text-xs opacity-80">
                ใช้กับ: {r.uses.join(", ")}
                {r.replacement ? ` · ตัวแทนที่ OpenAI แนะนำ: ${r.replacement}` : ""}
                {` · ตั้งค่าใน .env.prod: ${r.envs.join(", ")}`}
              </span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
