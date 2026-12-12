"use client";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { cn } from "@/lib/utils";

// Postmortems are stored with a YAML frontmatter block (title, tags, ...). Those fields are
// already shown in the UI, so the block is dropped instead of being rendered as text.
const FRONTMATTER = /^﻿?---\r?\n[\s\S]*?\r?\n---\r?\n?/;

export function stripFrontmatter(markdown: string): string {
  return markdown.replace(FRONTMATTER, "");
}

export function Markdown({ children, className }: { children: string; className?: string }) {
  return (
    <div className={cn("prose-md", className)}>
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{stripFrontmatter(children)}</ReactMarkdown>
    </div>
  );
}
