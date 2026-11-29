"""
Meditation mode — long-form faceless meditation / sleep / focus videos for a
separate YouTube channel.

Pipeline (meditation.pipeline.run_one):
  theme → images (AI → Pexels → generated art) → music (generated ambient +
  your music/ library) → 30–60+ min render (slow motion + fades) → checks
  → SEO + chapters → thumbnail → scheduled upload to the meditation channel.

Run:  python -m meditation --minutes 60
      python -m meditation auth        # connect the meditation channel once
"""
