/**
 * DmmIcon: brand glyph for FANZA / DMM.
 *
 * Single `currentColor` `<svg>` in a 24x24 viewBox (same contract as
 * `DlsiteIcon`), rendering a crisp geometric "D" emblem legible at 14-18px
 * in QAM store rows, library chips, and the Steam Store ownership ribbon.
 */
import { FC, ComponentPropsWithoutRef } from "react";

export interface DmmIconProps extends ComponentPropsWithoutRef<"svg"> {
  size?: number | string;
  color?: string;
}

export const DmmIcon: FC<DmmIconProps> = ({
  size = "1em",
  color,
  style,
  ...props
}) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    viewBox="0 0 24 24"
    width={size}
    height={size}
    fill="currentColor"
    style={{ color, ...style }}
    {...props}
  >
    <path
      fillRule="evenodd"
      d="M4 2h16a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zm2.5 4.5v11h5.8c3.6 0 6.2-2.3 6.2-5.5s-2.6-5.5-6.2-5.5H6.5zm2.7 2.4h2.9c2 0 3.5 1.3 3.5 3.1s-1.5 3.1-3.5 3.1H9.2V8.9z"
    />
  </svg>
);
