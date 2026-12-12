import Link from "next/link";
import { Compass } from "lucide-react";
import { EmptyState } from "@/components/empty-state";
import { Button } from "@/components/ui/button";

export default function NotFound() {
  return (
    <EmptyState
      icon={Compass}
      title="Page not found"
      description="That page doesn't exist in AutoOps."
      action={
        <Button asChild size="sm">
          <Link href="/">Back to overview</Link>
        </Button>
      }
      className="py-24"
    />
  );
}
