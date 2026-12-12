"use client";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { api, errorMessage } from "@/lib/api";
import { useProjects } from "@/lib/queries";
import type { PostmortemCreate, RcaCategory } from "@/lib/types";
import { postmortemHref } from "@/lib/routes";

export const CATEGORIES: RcaCategory[] = ["crash", "resource_exhaustion", "dependency_down", "bad_deploy", "config", "code_bug", "data_corruption", "network", "unknown"];
const NONE = "__none";

export function NewPostmortemDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const projects = useProjects();
  const qc = useQueryClient();
  const router = useRouter();
  const [f, setF] = useState({ title: "", project: NONE, service: "", category: "unknown" as RcaCategory, symptoms: "", root_cause: "", resolution: "", markdown: "", tags: "" });
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setF({ ...f, [k]: e.target.value });
  const create = useMutation({
    mutationFn: () => {
      const body: PostmortemCreate = {
        title: f.title,
        category: f.category,
        symptoms: f.symptoms,
        root_cause: f.root_cause,
        resolution: f.resolution,
        tags: f.tags.split(",").map((t) => t.trim()).filter(Boolean),
      };
      if (f.project !== NONE) body.project = f.project;
      if (f.service) body.service = f.service;
      if (f.markdown.trim()) body.markdown = f.markdown;
      return api.createPostmortem(body);
    },
    onSuccess: (pm) => {
      qc.invalidateQueries({ queryKey: ["postmortems"] });
      toast.success("Postmortem added", { description: "Embedded in Qdrant — future incidents can match it." });
      onOpenChange(false);
      router.push(postmortemHref(pm.id));
    },
    onError: (e) => toast.error("Couldn't save postmortem", { description: errorMessage(e) }),
  });
  const valid = f.title && f.symptoms && f.root_cause && f.resolution;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>New postmortem</DialogTitle>
          <DialogDescription>Teach AutoOps about a past incident. It is embedded and used by the Knowledge agent.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          <div className="grid gap-1.5">
            <Label htmlFor="pm-title">Title</Label>
            <Input id="pm-title" value={f.title} onChange={set("title")} placeholder="Redis evicted sessions during sale" />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="grid gap-1.5">
              <Label>Project</Label>
              <Select value={f.project} onValueChange={(v) => setF({ ...f, project: v })}>
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={NONE}>Any project</SelectItem>
                  {projects.data?.map((p) => (
                    <SelectItem key={p.project} value={p.project}>
                      {p.project}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="pm-svc">Service</Label>
              <Input id="pm-svc" value={f.service} onChange={set("service")} placeholder="redis" />
            </div>
            <div className="grid gap-1.5">
              <Label>Category</Label>
              <Select value={f.category} onValueChange={(v) => setF({ ...f, category: v as RcaCategory })}>
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {CATEGORIES.map((c) => (
                    <SelectItem key={c} value={c}>
                      {c}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="pm-sym">Symptoms</Label>
            <Textarea id="pm-sym" value={f.symptoms} onChange={set("symptoms")} className="min-h-14" placeholder="What alerted, what users saw" />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="pm-rc">Root cause</Label>
            <Textarea id="pm-rc" value={f.root_cause} onChange={set("root_cause")} className="min-h-14" />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="pm-res">Resolution</Label>
            <Textarea id="pm-res" value={f.resolution} onChange={set("resolution")} className="min-h-14" />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="pm-md">
              Full write-up <span className="font-normal text-muted-foreground">(markdown, optional — generated if empty)</span>
            </Label>
            <Textarea id="pm-md" value={f.markdown} onChange={set("markdown")} className="min-h-24 font-mono text-xs" />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="pm-tags">Tags</Label>
            <Input id="pm-tags" value={f.tags} onChange={set("tags")} placeholder="redis, oom, cache" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={() => create.mutate()} disabled={!valid || create.isPending}>
            Save &amp; embed
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
