/** Role-specific suggested questions, in the interface language. Questions only: nothing runs until sent. */
import type { Role } from "../api/client";
import type { Lang } from "../i18n";

const SUGGESTIONS: Record<Role, Record<Lang, string[]>> = {
  owner: {
    en: ["Which tasks are overdue?", "Which materials are short, and when are deliveries expected?", "Give me an overview of the project."],
    fi: ["Mitkä tehtävät ovat myöhässä?", "Mistä materiaaleista on vajetta, ja milloin toimituksia odotetaan?", "Anna yleiskatsaus projektista."],
  },
  manager: {
    en: ["Which door installations are overdue?", "Which tasks are waiting for materials?", "Highlight the blocked tasks in 3D."],
    fi: ["Mitkä ovien asennukset ovat myöhässä?", "Mitkä tehtävät odottavat materiaaleja?", "Korosta estetyt tehtävät 3D-mallissa."],
  },
  logistics: {
    en: ["Which materials are short, and when are deliveries expected?", "Which deliveries are late?", "Which material requests are waiting for review?"],
    fi: ["Mistä materiaaleista on vajetta, ja milloin toimituksia odotetaan?", "Mitkä toimitukset ovat myöhässä?", "Mitkä materiaalipyynnöt odottavat tarkastusta?"],
  },
  worker: {
    en: ["Which of my tasks are overdue?", "What materials are missing for my tasks?", "Highlight my open tasks in 3D."],
    fi: ["Mitkä tehtäväni ovat myöhässä?", "Mitä materiaaleja tehtävistäni puuttuu?", "Korosta avoimet tehtäväni 3D-mallissa."],
  },
  viewer: {
    en: ["How many doors are in the model?", "Show the windows on the First Floor.", "Which models does the project have?"],
    fi: ["Montako ovea mallissa on?", "Näytä ikkunat kerroksessa First Floor.", "Mitä malleja projektissa on?"],
  },
  // The assistant answers these roles from the model only: it has no service tools (v0.6.0 CP1).
  facility_manager: {
    en: ["How many doors are in the model?", "Show the windows on the First Floor."],
    fi: ["Montako ovea mallissa on?", "Näytä ikkunat kerroksessa First Floor."],
  },
  technician: {
    en: ["How many doors are in the model?", "Show the windows on the First Floor."],
    fi: ["Montako ovea mallissa on?", "Näytä ikkunat kerroksessa First Floor."],
  },
};

export function suggestions(role: Role | null, lang: Lang): string[] {
  return role ? SUGGESTIONS[role][lang] : [];
}

/** The question behind the "Explain the selected element" suggestion. */
export function explainSelected(lang: Lang): string {
  return lang === "fi"
    ? "Selitä valittu elementti: sen ominaisuudet ja siihen liittyvät tehtävät."
    : "Explain the selected element: its properties and its tasks.";
}
