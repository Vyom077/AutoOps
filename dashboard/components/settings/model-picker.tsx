"use client";
import { useState } from "react";
import { Check, ChevronsUpDown } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/popover";
import { Command, CommandEmpty, CommandGroup, CommandItem, CommandList } from "@/components/ui/command";

export function ModelPicker({ id, value, onChange, models }: { id: string; value: string; onChange: (v: string) => void; models: string[] }) {
  const [open, setOpen] = useState(false);
  const filtered = models.filter((m) => !value || m.toLowerCase().includes(value.toLowerCase()) || !open);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverAnchor asChild>
        <div className="relative">
          <Input
            id={id}
            value={value}
            onChange={(e) => {
              onChange(e.target.value);
              setOpen(true);
            }}
            onFocus={() => setOpen(true)}
            className="h-8 pr-8 font-mono text-[13px]"
            placeholder="model id"
            autoComplete="off"
          />
          <button type="button" onClick={() => setOpen(!open)} className="absolute top-1/2 right-2 -translate-y-1/2 text-muted-foreground" aria-label="Show models">
            <ChevronsUpDown className="size-3.5" />
          </button>
        </div>
      </PopoverAnchor>
      <PopoverContent align="start" className="w-(--radix-popover-trigger-width) min-w-64 p-0" onOpenAutoFocus={(e) => e.preventDefault()}>
        <Command shouldFilter={false}>
          <CommandList>
            <CommandEmpty>{models.length ? "No match — the typed id will be used as-is." : "No models listed (LLM offline). Type any model id."}</CommandEmpty>
            {filtered.length > 0 && (
              <CommandGroup heading="Available models">
                {(filtered.length ? filtered : models).map((m) => (
                  <CommandItem
                    key={m}
                    value={m}
                    onSelect={() => {
                      onChange(m);
                      setOpen(false);
                    }}
                    className="font-mono text-[13px]"
                  >
                    {m}
                    {m === value && <Check className="ml-auto" />}
                  </CommandItem>
                ))}
              </CommandGroup>
            )}
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}
