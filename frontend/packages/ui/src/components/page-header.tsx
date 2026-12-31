import type { ReactNode } from "react";

export interface PageHeaderProps {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
}

/** The heading row of a standard document page. */
export function PageHeader({ title, description, actions }: PageHeaderProps) {
  return (
    <div className="flex flex-col gap-3 @min-[36rem]/page:flex-row @min-[36rem]/page:flex-wrap @min-[36rem]/page:items-start @min-[36rem]/page:justify-between @min-[36rem]/page:gap-4">
      <div className="min-w-0 space-y-1 wrap-anywhere @min-[36rem]/page:flex-[1_1_15rem]">
        <h1 className="text-2xl font-semibold leading-tight tracking-tight text-foreground">
          {title}
        </h1>
        {description && (
          <p className="text-sm leading-relaxed text-muted-foreground">{description}</p>
        )}
      </div>
      {actions && (
        <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2 @min-[36rem]/page:justify-end">
          {actions}
        </div>
      )}
    </div>
  );
}
