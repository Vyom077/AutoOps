"use client";
import { useState } from "react";
import { ProjectEditor, emptyProfile } from "@/components/projects/project-editor";

/** Expert path: fill the whole profile by hand. The guided flow lives at /projects/new. */
export default function ManualProjectPage() {
  const [initial] = useState(() => emptyProfile());
  return <ProjectEditor initial={initial} isNew />;
}
