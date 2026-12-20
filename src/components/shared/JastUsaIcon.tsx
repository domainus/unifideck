/**
 * JastUsaIcon: brand glyph for JAST USA.
 *
 * Single `currentColor` `<svg>` in a 24x24 viewBox (same contract as
 * `GameVaultIcon`), rendering a stylized "J" emblem inside a rounded badge
 * with a star accent so it tints cleanly in QAM rows and store chips.
 */
import { FC, ComponentPropsWithoutRef } from "react";

export interface JastUsaIconProps extends ComponentPropsWithoutRef<"svg"> {
  size?: number | string;
  color?: string;
}

export const JastUsaIcon: FC<JastUsaIconProps> = ({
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
      d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1.3 4.5h2.6v7.4c0 2.8-1.7 4.4-4.5 4.4-2.1 0-3.7-.9-4.5-2.4l2.1-1.3c.4.8 1.2 1.3 2.2 1.3 1.3 0 2.1-.7 2.1-2.1V6.5zM8.5 7l.7 1.5 1.6.2-1.2 1.1.3 1.6L8.5 10.6 7.1 11.4l.3-1.6-1.2-1.1 1.6-.2L8.5 7z"
    />
  </svg>
);
