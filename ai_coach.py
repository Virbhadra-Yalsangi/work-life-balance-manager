import pandas as pd


def get_ai_weekly_coach_insights(
    week_df,
    total_hours,
    work_hours,
    sleep_hours,
    balance_score,
    latest_checkin=None,
):
    """Generates local health, pattern, and productivity coaching insights from weekly logs."""
    if week_df is None or not isinstance(week_df, pd.DataFrame) or week_df.empty:
        return (
            "### 📋 Weekly Routine Summary\n"
            "- **Status:** No activity logs found for the past 7 days.\n"
            "- **Next Step:** Log your daily Work, Sleep, Exercise, and personal hours using the sidebar or routine templates to unlock tailored weekly recommendations."
        )

    df_work = week_df.copy()
    df_work["duration_hours"] = pd.to_numeric(df_work.get("duration_hours", 0.0), errors="coerce").fillna(0.0)

    active_days = int(df_work["activity_date"].nunique()) if "activity_date" in df_work.columns else 1
    active_days = max(active_days, 1)

    avg_work_day = work_hours / active_days
    avg_sleep_day = sleep_hours / active_days

    exercise_hours = (
        float(df_work.loc[df_work["activity_type"] == "Exercise", "duration_hours"].sum())
        if "activity_type" in df_work.columns
        else 0.0
    )
    leisure_hours = (
        float(df_work.loc[df_work["activity_type"] == "Leisure", "duration_hours"].sum())
        if "activity_type" in df_work.columns
        else 0.0
    )

    # Day-of-week work & logging pattern detection
    pattern_notes = []
    if "activity_date" in df_work.columns:
        parsed_dates = pd.to_datetime(df_work["activity_date"], errors="coerce")
        df_work["_day_name"] = parsed_dates.dt.day_name()
        work_only = df_work[df_work.get("activity_type") == "Work"]
        if not work_only.empty:
            by_day = work_only.groupby("_day_name")["duration_hours"].sum().sort_values(ascending=False)
            peak_day = by_day.index[0]
            peak_hrs = float(by_day.iloc[0])
            if pd.notna(peak_day) and peak_hrs > 0:
                pattern_notes.append(f"Peak work day in this window was **{peak_day}** (**{peak_hrs:.1f} h** logged).")

        day_totals = df_work.groupby("_day_name")["duration_hours"].sum()
        low_days = [d for d, h in day_totals.items() if pd.notna(d) and h < 4.0]
        if low_days:
            preview_days = ", ".join(low_days[:3])
            pattern_notes.append(f"Lighter logging days spotted on **{preview_days}** (< 4.0h logged).")

    if balance_score >= 75:
        assessment = (
            f"Your routine looks well-structured over the last 7 days with a balance score of **{balance_score} / 100** "
            f"across **{active_days}** active day(s)."
        )
    elif balance_score >= 45:
        assessment = (
            f"Your routine shows moderate balance (**{balance_score} / 100**), with room to tighten "
            f"recovery and consistency across **{active_days}** active day(s)."
        )
    else:
        assessment = (
            f"Your balance score is **{balance_score} / 100**, indicating notable strain or uneven "
            f"time allocation across **{active_days}** active day(s)."
        )

    mood_label = ""
    mood_note = ""
    if isinstance(latest_checkin, dict) and latest_checkin.get("mood"):
        mood_label = str(latest_checkin["mood"])
        mood_note = str(latest_checkin.get("note") or "").strip()
        mood_suffix = f" (*Note: {mood_note}*)" if mood_note else ""
        assessment += f"\n\n- **Latest Daily Check-In:** **{mood_label}**{mood_suffix}"

    strengths = []
    if avg_sleep_day >= 7.0:
        strengths.append(f"Consistent sleep average of **{avg_sleep_day:.1f} h/day** supporting mental recovery.")
    if exercise_hours >= 3.0:
        strengths.append(f"Strong physical activity with **{exercise_hours:.1f} h** of exercise logged.")
    if total_hours >= 40.0:
        strengths.append(f"Solid tracking discipline with **{total_hours:.1f} h** total logged time.")
    if not strengths:
        strengths.append(f"Active tracking maintained across **{active_days}** day(s) (**{total_hours:.1f} h** logged).")

    improvements = []
    if avg_work_day > 8.5:
        improvements.append(
            f"**High Work Load:** Averaging **{avg_work_day:.1f} h/day** of work raises fatigue and burnout risk."
        )
    if avg_sleep_day < 7.0:
        improvements.append(
            f"**Sleep Deficit:** Averaging **{avg_sleep_day:.1f} h/day** of sleep is below the 7h+ recovery mark."
        )
    if exercise_hours < 2.5:
        improvements.append(
            f"**Low Exercise:** Only **{exercise_hours:.1f} h** of exercise logged; aim for short daily movement sessions."
        )
    if leisure_hours < 2.0:
        improvements.append(
            f"**Limited Downtime:** Only **{leisure_hours:.1f} h** of leisure logged to decompress."
        )
    for p_note in pattern_notes:
        improvements.append(f"**Weekly Pattern:** {p_note}")
    if not improvements:
        improvements.append("No major workload or recovery red flags detected; keep protecting your rest windows.")

    actions = []
    if mood_label == "Drained / Heavy":
        actions.append("Prioritize light recovery today—keep evening tasks minimal and protect an early wind-down.")
    elif mood_label == "Energized":
        actions.append("Use today's momentum for your highest-priority deep work block early, then lock in a clean stop time.")

    actions.extend([
        "Set a hard stop time for work blocks and take a 10-minute screen break every 60–90 minutes.",
        "Lock in a consistent wind-down routine before sleep to protect next-day focus.",
        "Schedule a short daily slot for Exercise or Personal Care before evening fatigue sets in.",
    ])

    strengths_md = "\n".join(f"- {item}" for item in strengths)
    improvements_md = "\n".join(f"- {item}" for item in improvements)
    actions_md = "\n".join(f"- {item}" for item in actions[:3])

    return (
        f"### 🌟 Overall Assessment\n{assessment}\n\n"
        f"### ⚡ Strengths\n{strengths_md}\n\n"
        f"### ⚠️ Areas of Improvement & Patterns\n{improvements_md}\n\n"
        f"### 🎯 Actionable Advice\n{actions_md}"
    )